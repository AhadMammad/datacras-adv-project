"""Reading the sources: one consistent snapshot per database, rows streamed as COPY CSV into Arrow."""
from __future__ import annotations

import io
import itertools
from collections.abc import Iterable, Iterator
from datetime import datetime
from typing import Self

import psycopg
import pyarrow as pa
import pyarrow.compute as pc
from psycopg import sql
from pyarrow import csv as pacsv

from .planner import Window
from .types import TS, csv_options, file_schema, map_pg_type

SESSION = "-c TimeZone=UTC -c DateStyle=ISO -c idle_in_transaction_session_timeout=0 -c statement_timeout=0"

SNAPSHOT_SQL = """
SELECT statement_timestamp(), pg_export_snapshot(),
       (SELECT oid FROM pg_database WHERE datname = current_database()),
       (SELECT min(xact_start) FROM pg_stat_activity
         WHERE datname = current_database() AND backend_xid IS NOT NULL AND pid <> pg_backend_pid())
"""

# Per table: relation OID, size in bytes over all leaves (largest first), and each leaf's filenode (reset guard).
# pg_partition_tree() returns nothing for a plain table, which is then its own only leaf.
EPOCH_SQL = """
SELECT t.name, r.oid::bigint, coalesce(sum(pg_relation_size(c.oid)), 0)::bigint,
       coalesce(jsonb_object_agg(c.relname, pg_relation_filenode(c.oid)) FILTER (WHERE c.oid IS NOT NULL), '{}')
FROM unnest(%s::text[]) AS t(name)
LEFT JOIN LATERAL (SELECT to_regclass(t.name)::oid AS oid) r ON true
LEFT JOIN LATERAL (SELECT p.relid::oid AS relid FROM pg_partition_tree(r.oid) p WHERE p.isleaf
                   UNION
                   SELECT k.oid FROM pg_class k WHERE k.oid = r.oid AND k.relkind = 'r') leaf ON true
LEFT JOIN pg_class c ON c.oid = leaf.relid
GROUP BY t.name, r.oid
"""


def connect(url: str, **kw) -> psycopg.Connection:
    return psycopg.connect(url, options=SESSION, application_name="advetl", **kw)


class DbSnapshot:
    """A REPEATABLE READ, READ ONLY transaction whose snapshot worker connections import, so every table
    of one database is read as of the same instant while tables are still read in parallel."""

    def __init__(self, db: str, url: str) -> None:
        self.db, self.url = db, url
        self.holder = connect(url)
        self.holder.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        self.holder.read_only = True
        self.hi, self.snapshot_id, self.db_oid, self.inflight_floor = self.holder.execute(SNAPSHOT_SQL).fetchone()

    def epochs(self, specs) -> dict[str, tuple[dict, int]]:
        """spec.key -> (source epoch, size in bytes)."""
        rows = self.holder.execute(EPOCH_SQL, ([s.fqn for s in specs],)).fetchall()
        by_fqn = {name: (rel_oid, est, filenodes) for name, rel_oid, est, filenodes in rows}
        out = {}
        for s in specs:
            rel_oid, est, filenodes = by_fqn[s.fqn]
            out[s.key] = ({"db_oid": int(self.db_oid), "rel_oid": rel_oid, "filenodes": filenodes}, int(est))
        return out

    def worker(self) -> psycopg.Connection:
        c = connect(self.url)
        self.attach(c)
        return c

    def attach(self, c: psycopg.Connection) -> None:
        """(Re)start `c`'s transaction on this snapshot; must be its first statement."""
        c.rollback()
        c.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        c.read_only = True
        c.execute(sql.SQL("SET TRANSACTION SNAPSHOT {}").format(sql.Literal(self.snapshot_id)))

    def close(self) -> None:
        try:
            self.holder.rollback()
        finally:
            self.holder.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def select_list(spec) -> sql.Composed:
    exprs = []
    for c in spec.columns:
        col = sql.Identifier(c.name)
        if map_pg_type(c.pg_type).utc_text:
            exprs.append(sql.SQL("({} AT TIME ZONE 'UTC') AS {}").format(col, col))
        else:
            exprs.append(col)
    return sql.SQL(", ").join(exprs)


def copy_query(spec, window: Window) -> sql.Composed:
    base = sql.SQL("SELECT {} FROM {}").format(select_list(spec), sql.Identifier(spec.schema, spec.name))
    if window.bounded:
        # COPY takes no bind parameters: the bounds are rendered as literals.
        base += sql.SQL(" WHERE {chg} > {lo} AND {chg} <= {hi}").format(
            chg=sql.Identifier(spec.change_column), lo=sql.Literal(window.lo), hi=sql.Literal(window.hi))
    return sql.SQL("COPY ({}) TO STDOUT (FORMAT csv)").format(base)


class ChunkReader(io.RawIOBase):
    """File-like view of an iterator of byte chunks, for pyarrow's CSV reader."""

    def __init__(self, chunks: Iterable[bytes]) -> None:
        self.it = iter(chunks)
        self.pending = memoryview(b"")

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while not self.pending:
            try:
                self.pending = memoryview(bytes(next(self.it)))
            except StopIteration:
                return 0
        n = min(len(b), len(self.pending))
        b[:n] = self.pending[:n]
        self.pending = self.pending[n:]
        return n


def parse_csv(chunks: Iterable[bytes], spec, block_bytes: int) -> Iterator[pa.RecordBatch]:
    """PostgreSQL CSV chunks -> RecordBatches of the source columns (CSV types). Empty input: no batches."""
    it = iter(chunks)
    first = next((c for c in it if c), None)
    if first is None:
        return
    raw = io.BufferedReader(ChunkReader(itertools.chain([first], it)), buffer_size=1 << 20)
    read, parse, convert = csv_options(spec, block_bytes)
    yield from pacsv.open_csv(raw, read_options=read, parse_options=parse, convert_options=convert)


def to_file_batch(batch: pa.RecordBatch, spec, schema: pa.Schema, load_id: str, extracted_at: datetime) -> pa.RecordBatch:
    """CSV types -> final types (naive UTC timestamps tagged UTC), plus the meta columns."""
    n = batch.num_rows
    cols = []
    for c, field in zip(spec.columns, schema):
        arr = batch.column(c.name)
        cols.append(pc.cast(arr, TS) if map_pg_type(c.pg_type).utc_text else arr)
    change = cols[[c.name for c in spec.columns].index(spec.change_column)]
    cols += [pa.repeat(pa.scalar(load_id, pa.string()), n), pa.repeat(pa.scalar(extracted_at, TS), n), change]
    return pa.RecordBatch.from_arrays(cols, schema=schema)


def stream_batches(conn: psycopg.Connection, spec, window: Window, block_bytes: int, load_id: str,
                   extracted_at: datetime) -> Iterator[pa.RecordBatch]:
    """COPY the window out of `conn` (already on the snapshot) as file-schema RecordBatches."""
    schema = file_schema(spec)
    with conn.cursor().copy(copy_query(spec, window)) as cp:
        for batch in parse_csv(cp, spec, block_bytes):
            yield to_file_batch(batch, spec, schema, load_id, extracted_at)
