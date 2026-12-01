"""Extract orchestration: recovery, planning, parallel table loads and the per-table commit protocol.

Per table: staging upload -> atomic rename into the partition directory (`written`) -> ADD PARTITION
(`registered`) -> one control-DB transaction marking the load `committed` and moving the watermark.
A partition is only registered once complete, and the watermark only moves with `committed`.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from .catalog import Catalog
from .control import ControlDB, Run
from .hdfs import Lake
from .hive import HiveClient, add_partition_sql, drop_partition_sql
from .naming import hive_db, partition_path, staging_path
from .planner import LoadPlan, plan_table
from .settings import Settings
from .source import DbSnapshot, stream_batches
from .types import file_schema
from .writer import ParquetRoller


def log(msg: str) -> None:
    print(f"[{datetime.now(UTC):%H:%M:%S}] {msg}", flush=True)


def crash_point(name: str) -> None:
    """Test hook: ADVETL_FAIL_AT=<name> kills the process here, with no cleanup, like a real crash."""
    if os.environ.get("ADVETL_FAIL_AT") == name:
        log(f"ADVETL_FAIL_AT={name}: simulating a crash")
        os._exit(97)


def make_lake(s: Settings) -> Lake:
    host, port = s.webhdfs_host_port
    return Lake(host, port, s.hdfs_user, s.hdfs_uri, s.webhdfs_data_proxy)


def make_hive(s: Settings) -> HiveClient:
    return HiveClient(s.hive_host, s.hive_port, s.hive_auth, s.hive_user)


@dataclass
class LoadResult:
    key: str
    mode: str
    reason: str
    status: str
    rows: int = 0
    bytes: int = 0
    files: int = 0
    seconds: float = 0.0
    error: str | None = None


class Resources:
    """Per-thread HiveServer2 sessions, WebHDFS clients and source connections, closed at the end."""

    def __init__(self, s: Settings) -> None:
        self.s = s
        self.local = threading.local()
        self.all: list = []
        self.mutex = threading.Lock()

    def _get(self, name: str, factory):
        obj = getattr(self.local, name, None)
        if obj is None:
            obj = factory()
            setattr(self.local, name, obj)
            with self.mutex:
                self.all.append(obj)
        return obj

    def hive(self) -> HiveClient:
        return self._get("hive", lambda: make_hive(self.s))

    def lake(self) -> Lake:
        return self._get("lake", lambda: make_lake(self.s))

    def source(self, snap: DbSnapshot):
        conns = self._get("sources", dict)
        c = conns.get(snap.db)
        if c is None or c.closed:
            c = conns[snap.db] = snap.worker()
            with self.mutex:
                self.all.append(c)
        else:
            snap.attach(c)
        return c

    def close(self) -> None:
        for obj in self.all:
            if hasattr(obj, "close") and not isinstance(obj, dict | Lake):
                with contextlib.suppress(Exception):  # shutdown
                    obj.close()


# ---------------------------------------------------------------------------- recovery
def recover(s: Settings, catalog: Catalog, ctl: ControlDB, lake: Lake, hive: HiveClient) -> list[str]:
    """Finish or undo loads a dead process left open, mark its runs failed, and empty the staging area.

    Complete (`written`/`registered`) loads newer than the table's last committed load roll forward;
    anything else rolls back, so the next run re-reads the same window from the old watermark.
    """
    msgs = []
    for ld in ctl.open_loads():
        spec = catalog.by_key.get(ld.key)
        wm = ctl.watermarks().get(ld.key)
        newer = wm is None or wm.last_load_pk < ld.load_pk
        final = ld.hdfs_path or (partition_path(s.lake_root, spec, ld.load_date, ld.load_id) if spec else None)
        if spec and ld.status in ("written", "registered") and newer and final and lake.exists(final):
            hive.execute(add_partition_sql(s.hive_db_prefix, spec, ld.load_date, ld.load_id, lake.uri(final)))
            ctl.commit_load(ld.load_pk)
            msgs.append(f"recovery: rolled forward {ld.key} (load {ld.load_pk}, {ld.status})")
            continue
        if spec:
            hive.execute(drop_partition_sql(s.hive_db_prefix, spec, ld.load_date, ld.load_id))
        for path in (final, ld.staging_path):
            if path:
                lake.delete(path)
        ctl.mark(ld.load_pk, "rolled_back", error=f"interrupted while {ld.status}; rolled back by recovery")
        msgs.append(f"recovery: rolled back {ld.key} (load {ld.load_pk}, {ld.status})")
    if n := ctl.fail_interrupted_runs():
        msgs.append(f"recovery: marked {n} interrupted run(s) failed")
    for leftover in lake.ls(s.staging_root):
        lake.delete(leftover)
        msgs.append(f"recovery: removed staging {leftover}")
    return msgs


# ---------------------------------------------------------------------------- one table
def extract_table(s: Settings, ctl: ControlDB, res: Resources, run: Run, plan: LoadPlan, epoch: dict,
                  snap: DbSnapshot) -> LoadResult:
    spec, t0 = plan.spec, time.time()
    load_date = run.started_at.astimezone(UTC).date()
    staging = staging_path(s.staging_root, run.load_id, spec)
    final = partition_path(s.lake_root, spec, load_date, run.load_id)
    spool = s.spool_dir / run.load_id / spec.db / spec.hive_table
    result = LoadResult(spec.key, plan.mode, plan.reason, "failed")
    load_pk = ctl.begin_load(run, plan, load_date, epoch, staging)
    stage = "running"
    lake, hive = res.lake(), res.hive()

    def upload(f) -> None:
        lake.put(f.path, f"{staging}/{f.path.name}")
        f.path.unlink()

    roller = ParquetRoller(file_schema(spec), spool, target_bytes=s.file_target_bytes,
                           row_group_rows=s.row_group_rows, compression=s.compression, on_file_closed=upload)
    try:
        conn = res.source(snap)
        for batch in stream_batches(conn, spec, plan.window, s.csv_block_bytes, run.load_id, snap.hi):
            roller.write(batch)
        rows, nbytes, files = roller.close()
        conn.rollback()
        result.rows, result.bytes, result.files = rows, nbytes, files
        if rows == 0:
            ctl.commit_load(load_pk, "empty", rows=0, bytes=0, files=0)
            result.status = "empty"
            return result
        crash_point("after_upload")

        lake.mkdirs(final.rsplit("/", 1)[0])
        lake.rename(staging, final)
        stage = "written"
        ctl.mark(load_pk, "written", hdfs_path=final, rows=rows, bytes=nbytes, files=files)
        crash_point("after_rename")

        hive.execute(add_partition_sql(s.hive_db_prefix, spec, load_date, run.load_id, lake.uri(final)))
        stage = "registered"
        ctl.mark(load_pk, "registered")
        crash_point("after_register")

        ctl.commit_load(load_pk)
        result.status = "committed"
        return result
    except Exception as e:  # noqa: BLE001 - one table's failure must not stop the others
        result.error = f"{type(e).__name__}: {e}"[:2000]
        roller.abort()
        undo = []
        if stage == "registered":
            undo.append(lambda: hive.execute(drop_partition_sql(s.hive_db_prefix, spec, load_date, run.load_id)))
        if stage != "running":
            undo.append(lambda: lake.delete(final))
        undo.append(lambda: lake.delete(staging))
        for step in undo:
            with contextlib.suppress(Exception):  # recovery in the next run finishes the cleanup
                step()
        with contextlib.suppress(Exception):
            ctl.mark(load_pk, "failed", error=result.error)
        return result
    finally:
        result.seconds = round(time.time() - t0, 2)
        shutil.rmtree(spool, ignore_errors=True)


# ---------------------------------------------------------------------------- run
def run_extract(s: Settings, catalog: Catalog, *, dbs: list[str] | None = None, tables: list[str] | None = None,
                full: bool = False, include_ref: bool = True, dry_run: bool = False) -> int:
    """Exit code: 0 all tables loaded, 1 some failed, 2 preflight failed or another extract is running."""
    specs = catalog.tables(dbs, tables, include_ref)
    ctl = ControlDB(s.control_url, s.control_schema)
    try:
        ctl.migrate()
        with ctl.lock() as got:
            if not got:
                log("another advetl extract holds the lock; exiting")
                return 2
            return _run_locked(s, catalog, ctl, specs, full, dry_run)
    finally:
        ctl.close()


def _run_locked(s: Settings, catalog: Catalog, ctl: ControlDB, specs, full: bool, dry_run: bool) -> int:
    lake = make_lake(s)
    ok, msg = lake.writable()
    if not ok:
        log(f"lake not writable: {msg} (make lake-up)")
        return 2
    hive = make_hive(s)
    try:
        have = {r[0] for r in hive.query("SHOW DATABASES")}
        if missing := sorted({hive_db(s.hive_db_prefix, sp.db) for sp in specs} - have):
            log(f"Hive databases missing: {', '.join(missing)}; run `advetl init` first")
            return 2
        if not dry_run:
            for m in recover(s, catalog, ctl, lake, hive):
                log(m)
    finally:
        hive.close()

    wms = ctl.watermarks()
    snaps: dict[str, DbSnapshot] = {}
    tasks: list[tuple[LoadPlan, dict, int]] = []
    errors: dict[str, str] = {}
    for db in dict.fromkeys(sp.db for sp in specs):
        db_specs = [sp for sp in specs if sp.db == db]
        try:
            snap = snaps[db] = DbSnapshot(db, s.source_urls[db])
            epochs = snap.epochs(db_specs)
        except Exception as e:  # noqa: BLE001 - the database's tables fail, the others go on
            errors[db] = f"{type(e).__name__}: {str(e).strip().splitlines()[0]}"
            log(f"{db}: cannot open snapshot: {errors[db]}")
            continue
        if snap.inflight_floor and snap.hi - snap.inflight_floor > s.lookback:
            log(f"{db}: a transaction open since {snap.inflight_floor:%H:%M:%S} holds the watermark back "
                f"by {snap.hi - snap.inflight_floor} (more than the {s.lookback} lookback)")
        for sp in db_specs:
            epoch, est = epochs[sp.key]
            plan = plan_table(sp, wms.get(sp.key), epoch, force_full=full, lookback=s.lookback,
                              hi=snap.hi, inflight_floor=snap.inflight_floor)
            tasks.append((plan, epoch, est))

    if dry_run:
        for plan, _, est in tasks:
            lo = f"{plan.window.lo:%Y-%m-%d %H:%M:%S}" if plan.window.lo else "-"
            print(f"{plan.spec.key:60s} {plan.mode:11s} {plan.reason:13s} lo={lo:19s} {est:>12,} bytes")
        for snap in snaps.values():
            snap.close()
        return 0 if not errors else 2

    run = ctl.start_run("extract", {"tables": len(specs), "full": full, "workers": s.workers,
                                    "lookback": str(s.lookback)}, catalog.model.source_sha[:12])
    log(f"run {run.load_id}: {len(tasks)} tables in {len(snaps)} databases, {s.workers} workers")
    remaining = {db: sum(1 for p, _, _ in tasks if p.spec.db == db) for db in snaps}
    results: list[LoadResult] = []
    res = Resources(s)
    t0 = time.time()
    try:
        with ThreadPoolExecutor(max_workers=s.workers) as pool:
            futures = {pool.submit(extract_table, s, ctl, res, run, plan, epoch, snaps[plan.spec.db]): plan
                       for plan, epoch, _ in sorted(tasks, key=lambda t: -t[2])}
            for f in as_completed(futures):
                r = f.result()
                results.append(r)
                tail = f" ERROR {r.error}" if r.error else ""
                log(f"{r.status:9s} {r.key} {r.mode} {r.rows:,} rows, {r.files} files, {r.seconds}s{tail}")
                db = futures[f].spec.db
                remaining[db] -= 1
                if remaining[db] == 0:
                    snaps.pop(db).close()
    finally:
        res.close()
        for snap in snaps.values():
            snap.close()
    with contextlib.suppress(Exception):  # tables were renamed away; the next run's recovery sweeps leftovers
        lake.delete(f"{s.staging_root}/{run.load_id}")

    for db, err in errors.items():
        results += [LoadResult(sp.key, "-", "-", "failed", error=err) for sp in specs if sp.db == db]
    failed = [r for r in results if r.status == "failed"]
    ok_count = len(results) - len(failed)
    status = "succeeded" if not failed else ("failed" if ok_count == 0 else "partial")
    rows, nbytes = sum(r.rows for r in results), sum(r.bytes for r in results)
    ctl.finish_run(run, status, tables_planned=len(specs), tables_ok=ok_count, tables_failed=len(failed),
                   rows_total=rows, bytes_total=nbytes,
                   error="; ".join(f"{r.key}: {r.error}" for r in failed[:20]) or None)
    summary = {"load_id": run.load_id, "status": status, "tables": len(results), "failed": len(failed),
               "rows": rows, "bytes": nbytes, "seconds": round(time.time() - t0, 1),
               "modes": {m: sum(1 for r in results if r.mode == m) for m in ("full", "incremental", "snapshot")},
               "failures": [asdict(r) for r in failed[:10]]}
    print(json.dumps(summary, default=str), flush=True)
    return 0 if not failed else 1

