"""HiveServer2 client (impyla) and the DDL advetl issues: raw databases, external tables, partitions."""
from __future__ import annotations

import contextlib
from datetime import date

from .naming import db_path, hive_db, table_path
from .types import META_COLUMNS, PARTITION_COLUMNS, map_pg_type

COMMENT_LIMIT = 4000  # metastore COLUMNS_V2."COMMENT" is varchar(4000)


def q(ident: str) -> str:
    """Backtick-quote an identifier (format, position and location are Hive keywords; _x needs quoting)."""
    return "`" + ident.replace("`", "``") + "`"


def lit(s: str) -> str:
    """Hive string literal. Hive uses backslash escapes: 'it''s' would be read as two literals, 'its'."""
    s = " ".join(str(s).split())  # newlines and runs of whitespace -> one space
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def comment(text: str, limit: int = COMMENT_LIMIT) -> str:
    text = " ".join(str(text).split())
    return lit(text if len(text) <= limit else text[: limit - 1] + "…")


def table_name(prefix: str, spec) -> str:
    return f"{q(hive_db(prefix, spec.db))}.{q(spec.hive_table)}"


def create_database_sql(prefix: str, system, hdfs_uri: str, root: str) -> str:
    return (f"CREATE DATABASE IF NOT EXISTS {q(hive_db(prefix, system.database))}\n"
            f"COMMENT {comment(f'Raw extract of {system.database} ({system.mimics})')}\n"
            f"LOCATION {lit(hdfs_uri + db_path(root, system.database))}\n"
            f"WITH DBPROPERTIES ('advetl.source'={lit(system.database)})")


def column_defs(spec) -> list[str]:
    cols = [f"  {q(c.name)} {map_pg_type(c.pg_type).hive_type} COMMENT {comment(c.comment)}" for c in spec.columns]
    cols += [f"  {q(n)} {hive_type} COMMENT {comment(text)}" for n, _, hive_type, text in META_COLUMNS]
    return cols


def table_properties(spec) -> dict[str, str]:
    return {
        "discover.partitions": "false",  # Hive 4 would otherwise register stray directories by itself
        "external.table.purge": "false",
        "advetl.source": spec.key,
        "advetl.primary_key": ",".join(spec.pk),
        "advetl.change_column": spec.change_column,
        "advetl.load_mode": spec.load_mode,
        "advetl.schema_hash": spec.schema_hash,
    }


def create_table_sql(prefix: str, spec, hdfs_uri: str, root: str) -> str:
    parts = ", ".join(f"{q(n)} {t} COMMENT {comment(c)}" for n, t, c in PARTITION_COLUMNS)
    props = ",\n  ".join(f"{lit(k)}={lit(v)}" for k, v in table_properties(spec).items())
    return (f"CREATE EXTERNAL TABLE IF NOT EXISTS {table_name(prefix, spec)} (\n" + ",\n".join(column_defs(spec)) + ")\n"
            f"COMMENT {comment(f'{spec.description} [source {spec.key}]')}\n"
            f"PARTITIONED BY ({parts})\n"
            f"STORED AS PARQUET\n"
            f"LOCATION {lit(hdfs_uri + table_path(root, spec))}\n"
            f"TBLPROPERTIES (\n  {props})")


def partition_spec(load_date: date, load_id: str) -> str:
    return f"{q('load_date')}={lit(f'{load_date:%Y-%m-%d}')}, {q('load_id')}={lit(load_id)}"


def add_partition_sql(prefix: str, spec, load_date: date, load_id: str, location: str) -> str:
    return (f"ALTER TABLE {table_name(prefix, spec)} ADD IF NOT EXISTS "
            f"PARTITION ({partition_spec(load_date, load_id)}) LOCATION {lit(location)}")


def drop_partition_sql(prefix: str, spec, load_date: date, load_id: str) -> str:
    return f"ALTER TABLE {table_name(prefix, spec)} DROP IF EXISTS PARTITION ({partition_spec(load_date, load_id)})"


def add_columns_sql(prefix: str, spec, names: list[str]) -> str:
    by_name = {c.name: c for c in spec.columns}
    cols = ", ".join(f"{q(n)} {map_pg_type(by_name[n].pg_type).hive_type} COMMENT {comment(by_name[n].comment)}"
                     for n in names)
    return f"ALTER TABLE {table_name(prefix, spec)} ADD COLUMNS ({cols})"


class HiveClient:
    """One HiveServer2 session. Not thread-safe: use one per thread."""

    def __init__(self, host: str, port: int, auth: str = "PLAIN", user: str = "hive", timeout: int = 120) -> None:
        from impala.dbapi import (
            connect,  # imported lazily: offline tests don't need a server
        )

        kwargs = {"password": "unused"} if auth == "PLAIN" else {}
        self.conn = connect(host=host, port=port, auth_mechanism=auth, user=user, timeout=timeout, **kwargs)
        self.cur = self.conn.cursor()

    def execute(self, stmt: str) -> None:
        self.cur.execute(stmt)

    def query(self, stmt: str) -> list[tuple]:
        self.cur.execute(stmt)
        return self.cur.fetchall()

    def close(self) -> None:
        for x in (self.cur, self.conn):
            with contextlib.suppress(Exception):  # best effort on shutdown
                x.close()
