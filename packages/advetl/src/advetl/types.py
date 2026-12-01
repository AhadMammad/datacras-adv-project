"""PostgreSQL -> Arrow -> Hive type mapping for the extract.

Rows are read with COPY ... (FORMAT csv) and parsed by pyarrow's CSV reader, so each type also has a
SELECT expression (how it is rendered as CSV text) and the Arrow type the CSV reader parses it into.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import pyarrow as pa
from pyarrow import csv as pacsv

NUMERIC_RE = re.compile(r"numeric\((\d+),(\d+)\)")
CHAR_RE = re.compile(r"char\((\d+)\)")
MAX_DECIMAL_PRECISION = 38
TS = pa.timestamp("us", tz="UTC")

# Columns advetl adds to every table, after the source columns.
META_COLUMNS: list[tuple[str, pa.DataType, str, str]] = [
    ("_load_id", pa.string(), "STRING", "advetl load id (same as the load_id partition)"),
    ("_extracted_at", TS, "TIMESTAMP", "Source snapshot time of the extract, UTC"),
    ("_source_updated_at", TS, "TIMESTAMP", "Source change column (updated_at), UTC"),
]
PARTITION_COLUMNS: list[tuple[str, str, str]] = [
    ("load_date", "DATE", "UTC date of the extract run"),
    ("load_id", "STRING", "Extract run id"),
]
RESERVED = {n for n, *_ in META_COLUMNS} | {n for n, *_ in PARTITION_COLUMNS}


class UnsupportedType(ValueError):
    pass


@dataclass(frozen=True)
class TypeMap:
    pg: str
    csv_type: pa.DataType  # what the CSV reader parses
    arrow_type: pa.DataType  # what is written to Parquet
    hive_type: str
    utc_text: bool = False  # timestamptz: rendered AT TIME ZONE 'UTC', parsed naive, tagged UTC


SIMPLE = {
    "text": TypeMap("text", pa.string(), pa.string(), "STRING"),
    "uuid": TypeMap("uuid", pa.string(), pa.string(), "STRING"),
    "integer": TypeMap("integer", pa.int32(), pa.int32(), "INT"),
    "bigint": TypeMap("bigint", pa.int64(), pa.int64(), "BIGINT"),
    "boolean": TypeMap("boolean", pa.bool_(), pa.bool_(), "BOOLEAN"),
    "date": TypeMap("date", pa.date32(), pa.date32(), "DATE"),
    "timestamptz": TypeMap("timestamptz", pa.timestamp("us"), TS, "TIMESTAMP", utc_text=True),
}


def map_pg_type(pg_type: str) -> TypeMap:
    if t := SIMPLE.get(pg_type):
        return t
    if m := NUMERIC_RE.fullmatch(pg_type):
        p, s = int(m.group(1)), int(m.group(2))
        if p > MAX_DECIMAL_PRECISION:
            raise UnsupportedType(f"{pg_type}: precision above {MAX_DECIMAL_PRECISION}")
        d = pa.decimal128(p, s)
        return TypeMap(pg_type, d, d, f"DECIMAL({p},{s})")
    if CHAR_RE.fullmatch(pg_type):  # PostgreSQL pads char(n) with spaces; kept as is
        return TypeMap(pg_type, pa.string(), pa.string(), "STRING")
    raise UnsupportedType(f"no mapping for PostgreSQL type {pg_type!r}")


def data_schema(spec) -> pa.Schema:
    """Source columns as parsed from CSV."""
    return pa.schema([pa.field(c.name, map_pg_type(c.pg_type).csv_type, nullable=c.nullable) for c in spec.columns])


def file_schema(spec) -> pa.Schema:
    """Columns of the Parquet files: source columns in final types, then the meta columns."""
    fields = [pa.field(c.name, map_pg_type(c.pg_type).arrow_type, nullable=c.nullable) for c in spec.columns]
    fields += [pa.field(n, t, nullable=False) for n, t, _, _ in META_COLUMNS]
    return pa.schema(fields)


def csv_options(spec, block_bytes: int) -> tuple[pacsv.ReadOptions, pacsv.ParseOptions, pacsv.ConvertOptions]:
    schema = data_schema(spec)
    read = pacsv.ReadOptions(column_names=schema.names, block_size=block_bytes, use_threads=True)
    parse = pacsv.ParseOptions(newlines_in_values=True)
    # PostgreSQL CSV writes NULL as an unquoted empty field and '' as "": keep them apart.
    convert = pacsv.ConvertOptions(column_types=dict(zip(schema.names, schema.types)), null_values=[""],
                                   strings_can_be_null=True, quoted_strings_can_be_null=False,
                                   true_values=["t"], false_values=["f"])
    return read, parse, convert
