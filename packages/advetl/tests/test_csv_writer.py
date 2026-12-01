"""CSV (as PostgreSQL COPY writes it) -> Arrow -> Parquet fidelity, without a database."""
# ruff: noqa: F811 - fixtures are imported explicitly and then requested by name
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pyarrow.parquet as pq
from advetl.planner import Window
from advetl.source import copy_query, parse_csv, to_file_batch
from advetl.types import file_schema
from advetl.writer import ParquetRoller
from advetl_fixtures import catalog, event_spec, ref_spec, spec, tiny_spec  # noqa: F401 - pytest fixtures

# NULL is an unquoted empty field, '' is "", embedded newline and quote are quoted.
CSV = (
    b'0193f451-a278-7c59-a871-57a806fc2150,"multi\nline ""quoted""",USD,1,1099511627776,t,12345678.12,2026-01-31,'
    b'2026-03-29 01:30:00.123456\n'
    b'0193f451-a278-7c59-a871-57a806fc2151,"",EU ,-2,,f,-0.50,,2026-11-19 23:59:59\n'
    b'0193f451-a278-7c59-a871-57a806fc2152,,,,,,,,2026-11-19 00:00:00\n'
)
EXTRACTED = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)


def rows(spec, chunks):
    schema = file_schema(spec)
    out = [to_file_batch(b, spec, schema, "L1", EXTRACTED) for b in parse_csv(chunks, spec, 1 << 20)]
    return out, schema


def test_values_survive_exactly(tiny_spec):
    batches, _ = rows(tiny_spec, [CSV[:37], CSV[37:90], CSV[90:]])  # chunk borders inside fields
    t = batches[0].to_pylist()
    assert t[0]["name"] == 'multi\nline "quoted"'
    assert (t[1]["name"], t[2]["name"]) == ("", None)  # '' and NULL stay apart
    assert t[1]["ccy"] == "EU "  # char(n) padding kept
    assert (t[0]["n"], t[0]["big"], t[1]["big"]) == (1, 2**40, None)
    assert (t[0]["flag"], t[1]["flag"], t[2]["flag"]) == (True, False, None)
    assert (t[0]["amount"], t[1]["amount"]) == (Decimal("12345678.12"), Decimal("-0.50"))
    assert (t[0]["day"], t[1]["day"]) == (date(2026, 1, 31), None)
    assert t[0]["updated_at"] == datetime(2026, 3, 29, 1, 30, 0, 123456, tzinfo=UTC)
    assert t[0]["_source_updated_at"] == t[0]["updated_at"]
    assert (t[0]["_load_id"], t[0]["_extracted_at"]) == ("L1", EXTRACTED)


def test_empty_input_yields_nothing(tiny_spec):
    assert rows(tiny_spec, [])[0] == [] and rows(tiny_spec, [b"", b""])[0] == []


def test_parquet_files_roll_and_carry_logical_types(tiny_spec, tmp_path):
    batches, schema = rows(tiny_spec, [CSV])
    closed = []
    roller = ParquetRoller(schema, tmp_path, target_bytes=1, row_group_rows=2, compression="snappy",
                           on_file_closed=closed.append)
    for _ in range(3):
        roller.write(batches[0])
    total_rows, total_bytes, files = roller.close()
    assert (total_rows, files) == (9, len(closed)) and files >= 2
    meta = pq.ParquetFile(closed[0].path)
    pschema = meta.schema_arrow
    assert pschema.field("amount").type.precision == 18
    assert str(pschema.field("updated_at").type) == "timestamp[us, tz=UTC]"
    col = meta.metadata.row_group(0).column(pschema.get_field_index("updated_at"))
    assert col.compression == "SNAPPY"
    assert "isAdjustedToUTC=true" in str(meta.schema.column(pschema.get_field_index("updated_at")).logical_type)
    assert sum(f.rows for f in closed) == 9 and total_bytes == sum(f.bytes for f in closed)


def test_copy_query(tiny_spec):
    lo, hi = EXTRACTED - timedelta(hours=1), EXTRACTED
    inc = copy_query(tiny_spec, Window(lo, hi, bounded=True)).as_string(None)
    assert inc.startswith('COPY (SELECT "id", "name", "ccy"')
    assert '''("updated_at" AT TIME ZONE 'UTC') AS "updated_at" FROM "client"."advertiser"''' in inc
    assert ('''WHERE "updated_at" > '2026-11-19 11:00:00+00:00'::timestamptz'''
            ''' AND "updated_at" <= '2026-11-19 12:00:00+00:00'::timestamptz''') in inc
    assert inc.endswith("TO STDOUT (FORMAT csv)")
    assert "WHERE" not in copy_query(tiny_spec, Window(None, hi, bounded=False)).as_string(None)
