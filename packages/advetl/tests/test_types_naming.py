# ruff: noqa: F811 - fixtures are imported explicitly and then requested by name
from datetime import UTC, date, datetime

import pyarrow as pa
import pytest
from advetl.naming import make_load_id, partition_path, staging_path, table_path
from advetl.types import UnsupportedType, file_schema, map_pg_type
from advetl_fixtures import catalog, event_spec, ref_spec, spec, tiny_spec  # noqa: F401 - pytest fixtures


@pytest.mark.parametrize("pg,arrow,hive", [
    ("text", pa.string(), "STRING"), ("uuid", pa.string(), "STRING"), ("char(3)", pa.string(), "STRING"),
    ("integer", pa.int32(), "INT"), ("bigint", pa.int64(), "BIGINT"), ("boolean", pa.bool_(), "BOOLEAN"),
    ("date", pa.date32(), "DATE"), ("numeric(18,2)", pa.decimal128(18, 2), "DECIMAL(18,2)"),
    ("timestamptz", pa.timestamp("us", tz="UTC"), "TIMESTAMP"),
])
def test_type_mapping(pg, arrow, hive):
    t = map_pg_type(pg)
    assert (t.arrow_type, t.hive_type) == (arrow, hive)


@pytest.mark.parametrize("pg", ["jsonb", "text[]", "numeric(40,2)", "interval"])
def test_unknown_types_fail(pg):
    with pytest.raises(UnsupportedType):
        map_pg_type(pg)


def test_file_schema_appends_meta_columns(spec):
    names = file_schema(spec).names
    assert names[: len(spec.columns)] == [c.name for c in spec.columns]
    assert names[len(spec.columns):] == ["_load_id", "_extracted_at", "_source_updated_at"]


def test_paths(spec):
    root, lid = "/warehouse/raw", "20261119T081500Z-7"
    assert table_path(root, spec) == "/warehouse/raw/crm_db/client__advertiser"
    assert partition_path(root, spec, date(2026, 11, 19), lid) == \
        "/warehouse/raw/crm_db/client__advertiser/load_date=2026-11-19/load_id=20261119T081500Z-7"
    stage = staging_path(root + "/_staging", lid, spec)
    assert stage == "/warehouse/raw/_staging/20261119T081500Z-7/crm_db/client__advertiser"
    assert not stage.startswith(root + "/crm_db/")


def test_load_id_sorts_by_time():
    a = make_load_id(9, datetime(2026, 11, 19, 8, 0, tzinfo=UTC))
    b = make_load_id(10, datetime(2026, 11, 19, 9, 0, tzinfo=UTC))
    assert a == "20261119T080000Z-9" and a < b
