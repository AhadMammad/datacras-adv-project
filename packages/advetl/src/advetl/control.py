"""The control database (etl_control): migrations, the run lock, runs, table loads and watermarks."""
from __future__ import annotations

import contextlib
import json
import socket
import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime
from importlib import resources

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from . import __version__
from .naming import make_load_id
from .planner import LoadPlan, Watermark

OPEN = ("running", "written", "registered")


@dataclass(frozen=True)
class Run:
    run_id: int
    load_id: str
    started_at: datetime


@dataclass(frozen=True)
class TableLoad:
    load_pk: int
    run_id: int
    source_db: str
    source_schema: str
    source_table: str
    mode: str
    status: str
    load_date: date
    load_id: str
    staging_path: str | None
    hdfs_path: str | None
    watermark_new: datetime
    source_epoch: dict
    schema_hash: str
    rows: int | None
    bytes: int | None
    files: int | None

    @property
    def key(self) -> str:
        return f"{self.source_db}.{self.source_schema}.{self.source_table}"


class ControlDB:
    """All writes autocommit, except commit_load (one transaction). A lock serializes the worker threads."""

    def __init__(self, url: str, schema: str = "etl") -> None:
        self.schema = schema
        if not schema.isidentifier():
            raise ValueError(f"control schema {schema!r} must be a plain identifier")
        self.conn = psycopg.connect(url, autocommit=True, application_name="advetl", row_factory=dict_row,
                                    options=f"-c search_path={schema}")
        self.mutex = threading.RLock()

    def close(self) -> None:
        self.conn.close()

    def _exec(self, query, params=None) -> list[dict]:
        with self.mutex:
            cur = self.conn.execute(query, params)
            return cur.fetchall() if cur.description else []

    # ------------------------------------------------------------ schema
    def migrate(self) -> list[str]:
        """Apply missing migrations/NNN_*.sql in order, each in one transaction; returns the applied names."""
        files = sorted(f for f in resources.files("advetl.migrations").iterdir() if f.name.endswith(".sql"))
        applied = []
        with self.mutex, self.conn.transaction():
            self.conn.execute("SELECT pg_advisory_xact_lock(hashtext('advetl.migrate'))")
            self.conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema)))
            self.conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version int PRIMARY KEY, name text NOT NULL,"
                              " applied_at timestamptz NOT NULL DEFAULT now())")
            done = {r["version"] for r in self.conn.execute("SELECT version FROM schema_migrations").fetchall()}
            for f in files:
                version = int(f.name.split("_", 1)[0])
                if version not in done:
                    self.conn.execute(f.read_text())
                    self.conn.execute("INSERT INTO schema_migrations (version, name) VALUES (%s, %s)", (version, f.name))
                    applied.append(f.name)
        return applied

    def drop_schema(self) -> None:
        self._exec(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema)))

    @contextlib.contextmanager
    def lock(self):
        """Session advisory lock held while one extract runs; yields False if another extract holds it."""
        key = f"advetl.extract:{self.schema}"
        got = self._exec("SELECT pg_try_advisory_lock(hashtext(%s)) AS ok", (key,))[0]["ok"]
        try:
            yield got
        finally:
            if got:
                self._exec("SELECT pg_advisory_unlock(hashtext(%s))", (key,))

    # ------------------------------------------------------------ runs
    def start_run(self, command: str, args: dict, model_sha: str) -> Run:
        r = self._exec("INSERT INTO run (command, args, host, advetl_version, model_sha) VALUES (%s, %s, %s, %s, %s)"
                       " RETURNING run_id, started_at",
                       (command, json.dumps(args, default=str), socket.gethostname(), __version__, model_sha))[0]
        load_id = make_load_id(r["run_id"], r["started_at"].astimezone(UTC))
        self._exec("UPDATE run SET load_id = %s WHERE run_id = %s", (load_id, r["run_id"]))
        return Run(r["run_id"], load_id, r["started_at"])

    def finish_run(self, run: Run, status: str, **totals) -> None:
        cols = ["status", "finished_at"] + list(totals)
        sets = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(c)) if c != "finished_at"
                                  else sql.SQL("finished_at = now()") for c in cols)
        self._exec(sql.SQL("UPDATE run SET {} WHERE run_id = %s").format(sets),
                   [status, *totals.values(), run.run_id])

    def fail_interrupted_runs(self) -> int:
        return len(self._exec("UPDATE run SET status = 'failed', finished_at = now(), error = 'interrupted'"
                              " WHERE status = 'running' RETURNING run_id"))

    # ------------------------------------------------------------ loads
    def watermarks(self) -> dict[str, Watermark]:
        rows = self._exec("SELECT * FROM watermark")
        return {f"{r['source_db']}.{r['source_schema']}.{r['source_table']}":
                Watermark(r["watermark"], r["last_load_pk"], r["source_epoch"], r["schema_hash"]) for r in rows}

    def _load(self, r: dict) -> TableLoad:
        return TableLoad(**{k: r[k] for k in TableLoad.__dataclass_fields__})

    def open_loads(self) -> list[TableLoad]:
        rows = self._exec("SELECT l.*, r.load_id FROM table_load l JOIN run r USING (run_id)"
                          " WHERE l.status = ANY(%s) ORDER BY l.load_pk", (list(OPEN),))
        return [self._load(r) for r in rows]

    def committed_loads(self, spec) -> list[TableLoad]:
        rows = self._exec("SELECT l.*, r.load_id FROM table_load l JOIN run r USING (run_id)"
                          " WHERE (l.source_db, l.source_schema, l.source_table) = (%s, %s, %s)"
                          " AND l.status = 'committed' ORDER BY l.load_pk", (spec.db, spec.schema, spec.name))
        return [self._load(r) for r in rows]

    def begin_load(self, run: Run, plan: LoadPlan, load_date: date, epoch: dict, staging_path: str) -> int:
        s = plan.spec
        return self._exec(
            "INSERT INTO table_load (run_id, source_db, source_schema, source_table, hive_table, mode, mode_reason,"
            " window_lo, window_hi, watermark_new, load_date, staging_path, source_epoch, schema_hash)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING load_pk",
            (run.run_id, s.db, s.schema, s.name, s.hive_table, plan.mode, plan.reason, plan.window.lo, plan.window.hi,
             plan.watermark_new, load_date, staging_path, json.dumps(epoch), s.schema_hash))[0]["load_pk"]

    def mark(self, load_pk: int, status: str, **fields) -> None:
        stamp = {"written": "written_at", "registered": "registered_at"}.get(status)
        if status in ("failed", "rolled_back", "purged"):
            stamp = "finished_at"
        sets = [sql.SQL("status = %s")] + [sql.SQL("{} = %s").format(sql.Identifier(k)) for k in fields]
        if stamp:
            sets.append(sql.SQL("{} = now()").format(sql.Identifier(stamp)))
        self._exec(sql.SQL("UPDATE table_load SET {} WHERE load_pk = %s").format(sql.SQL(", ").join(sets)),
                   [status, *fields.values(), load_pk])

    def commit_load(self, load: TableLoad | int, status: str = "committed", **fields) -> None:
        """One transaction: the load becomes `committed` (or `empty`) and the table's watermark moves to it."""
        load_pk = load if isinstance(load, int) else load.load_pk
        sets = [sql.SQL("status = %s"), sql.SQL("finished_at = now()")]
        sets += [sql.SQL("{} = %s").format(sql.Identifier(k)) for k in fields]
        with self.mutex, self.conn.transaction():
            self.conn.execute(sql.SQL("UPDATE table_load SET {} WHERE load_pk = %s").format(sql.SQL(", ").join(sets)),
                              [status, *fields.values(), load_pk])
            self.conn.execute(
                "INSERT INTO watermark AS w (source_db, source_schema, source_table, watermark, last_load_pk,"
                "  last_full_load_pk, source_epoch, schema_hash)"
                " SELECT source_db, source_schema, source_table, watermark_new, load_pk,"
                "   CASE WHEN mode <> 'incremental' THEN load_pk END, source_epoch, schema_hash"
                " FROM table_load WHERE load_pk = %s"
                " ON CONFLICT (source_db, source_schema, source_table) DO UPDATE SET"
                "   watermark = excluded.watermark, last_load_pk = excluded.last_load_pk,"
                "   last_full_load_pk = coalesce(excluded.last_full_load_pk, w.last_full_load_pk),"
                "   source_epoch = excluded.source_epoch, schema_hash = excluded.schema_hash, updated_at = now()",
                (load_pk,))

    # ------------------------------------------------------------ maintenance / status
    def delete_watermarks(self, specs) -> int:
        n = 0
        for s in specs:
            n += len(self._exec("DELETE FROM watermark WHERE (source_db, source_schema, source_table) = (%s, %s, %s)"
                                " RETURNING 1", (s.db, s.schema, s.name)))
        return n

    def purge_loads(self, specs) -> None:
        for s in specs:
            self._exec("UPDATE table_load SET status = 'purged', finished_at = now()"
                       " WHERE (source_db, source_schema, source_table) = (%s, %s, %s) AND status = 'committed'",
                       (s.db, s.schema, s.name))

    def recent_runs(self, limit: int) -> list[dict]:
        return self._exec("SELECT run_id, load_id, status, started_at, finished_at - started_at AS took,"
                          " tables_ok, tables_failed, rows_total, bytes_total, error"
                          " FROM run ORDER BY run_id DESC LIMIT %s", (limit,))

    def table_status(self, dbs: list[str] | None) -> list[dict]:
        if dbs:
            return self._exec("SELECT * FROM v_table_status WHERE source_db = ANY(%s)"
                              " ORDER BY source_db, source_schema, source_table", (dbs,))
        return self._exec("SELECT * FROM v_table_status ORDER BY source_db, source_schema, source_table")
