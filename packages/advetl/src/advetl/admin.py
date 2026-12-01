"""advetl check / init / reset-state."""
from __future__ import annotations

from .catalog import Catalog, TableSpec, diff_live
from .control import ControlDB
from .extract import log, make_hive, make_lake
from .hive import (
    add_columns_sql,
    add_partition_sql,
    create_database_sql,
    create_table_sql,
    lit,
    q,
    table_name,
)
from .naming import hive_db, table_path
from .settings import Settings
from .source import connect
from .types import META_COLUMNS, map_pg_type

META = {n for n, *_ in META_COLUMNS}


def check(s: Settings, catalog: Catalog, dbs: list[str] | None) -> int:
    """Every dependency reachable and the model matching the live sources. Exit 0 ok, 2 otherwise."""
    results: list[tuple[str, bool, str]] = []
    for db in dbs or list(catalog.systems):
        try:
            with connect(s.source_urls[db], connect_timeout=5) as c:
                problems = diff_live(c, catalog.tables([db]))
            results.append((f"source {db}", not problems,
                            "model matches" if not problems else f"{len(problems)} differences: " + "; ".join(problems[:3])))
        except Exception as e:  # noqa: BLE001 - reported
            results.append((f"source {db}", False, str(e).strip().splitlines()[0]))
    try:
        ctl = ControlDB(s.control_url, s.control_schema)
        ctl.close()
        results.append(("control db", True, s.control_url.rsplit("@", 1)[-1]))
    except Exception as e:  # noqa: BLE001
        results.append(("control db", False, str(e).strip().splitlines()[0]))
    ok, msg = make_lake(s).writable()
    results.append(("hdfs (webhdfs)", ok, msg if not ok else s.webhdfs_url))
    try:
        hive = make_hive(s)
        hive.query("SELECT 1")
        hive.close()
        results.append(("hiveserver2", True, f"{s.hive_host}:{s.hive_port}"))
    except Exception as e:  # noqa: BLE001
        results.append(("hiveserver2", False, f"{type(e).__name__}: {e}"))
    for name, good, detail in results:
        print(f"{'ok  ' if good else 'FAIL'} {name:22s} {detail}")
    return 0 if all(g for _, g, _ in results) else 2


def hive_columns(hive, prefix: str, spec: TableSpec) -> list[tuple[str, str]]:
    """Data columns of the existing Hive table, in order (partition columns excluded)."""
    out = []
    for name, ty, *_ in hive.query(f"DESCRIBE {table_name(prefix, spec)}"):
        name = (name or "").strip()
        if not name or name.startswith("#"):
            break
        out.append((name, (ty or "").strip().upper()))
    return out


def readd_partitions(s: Settings, ctl: ControlDB, lake, hive, spec: TableSpec) -> int:
    n = 0
    for ld in ctl.committed_loads(spec):
        if ld.hdfs_path and lake.exists(ld.hdfs_path):
            hive.execute(add_partition_sql(s.hive_db_prefix, spec, ld.load_date, ld.load_id, lake.uri(ld.hdfs_path)))
            n += 1
    return n


def init(s: Settings, catalog: Catalog, dbs: list[str] | None, recreate: list[str] | None) -> int:
    """Idempotent: control schema, lake directories, Hive databases and tables; schema drift handled."""
    ctl = ControlDB(s.control_url, s.control_schema)
    for m in ctl.migrate():
        log(f"control: applied {m}")
    lake = make_lake(s)
    ok, msg = lake.writable()
    if not ok:
        log(f"lake not writable: {msg} (make lake-up)")
        return 2
    for path in (s.lake_root, s.staging_root):
        lake.mkdirs(path)
    hive = make_hive(s)
    recreate_keys = {sp.key for sp in catalog.tables(dbs, recreate)} if recreate else set()
    created = altered = recreated = kept = 0
    blocked = []
    try:
        for db in dbs or list(catalog.systems):
            hive.execute(create_database_sql(s.hive_db_prefix, catalog.systems[db], s.hdfs_uri, s.lake_root))
            existing = {r[0] for r in hive.query(f"SHOW TABLES IN {q(hive_db(s.hive_db_prefix, db))}")}
            for spec in catalog.tables([db]):
                ddl = create_table_sql(s.hive_db_prefix, spec, s.hdfs_uri, s.lake_root)
                if spec.key in recreate_keys:
                    hive.execute(f"DROP TABLE IF EXISTS {table_name(s.hive_db_prefix, spec)}")  # external: data stays
                    hive.execute(ddl)
                    n = readd_partitions(s, ctl, lake, hive, spec)
                    log(f"recreated {spec.key} with {n} partitions")
                    recreated += 1
                elif spec.hive_table not in existing:
                    hive.execute(ddl)
                    created += 1
                else:
                    props = dict(hive.query(f"SHOW TBLPROPERTIES {table_name(s.hive_db_prefix, spec)}"))
                    if props.get("advetl.schema_hash") == spec.schema_hash:
                        kept += 1
                    elif new := appended_columns(hive_columns(hive, s.hive_db_prefix, spec), spec):
                        hive.execute(add_columns_sql(s.hive_db_prefix, spec, new))
                        hive.execute(f"ALTER TABLE {table_name(s.hive_db_prefix, spec)} SET TBLPROPERTIES "
                                     f"('advetl.schema_hash'={lit(spec.schema_hash)})")
                        log(f"{spec.key}: added columns {', '.join(new)}")
                        altered += 1
                    else:
                        blocked.append(spec.key)
    finally:
        hive.close()
        ctl.close()
    log(f"init: {created} tables created, {kept} unchanged, {altered} altered, {recreated} recreated")
    if blocked:
        log(f"schema changed beyond added columns for {len(blocked)} table(s): {', '.join(blocked[:10])}; "
            f"run `advetl init --recreate TABLE` for each")
        return 1
    return 0


def appended_columns(existing: list[tuple[str, str]], spec: TableSpec) -> list[str] | None:
    """New source columns if the change only appends columns (old data columns are a prefix), else None."""
    old = [(n, t) for n, t in existing if n not in META]
    want = [(c.name, map_pg_type(c.pg_type).hive_type) for c in spec.columns]
    if len(want) <= len(old) or want[: len(old)] != old:
        return None
    return [n for n, _ in want[len(old):]]


def reset_state(s: Settings, catalog: Catalog, dbs: list[str] | None, tables: list[str] | None,
                purge: bool) -> int:
    """Forget watermarks (the next extract is full); --purge-data also deletes the extracted data."""
    specs = catalog.tables(dbs, tables)
    ctl = ControlDB(s.control_url, s.control_schema)
    ctl.migrate()
    try:
        with ctl.lock() as got:
            if not got:
                log("an extract is running; try again later")
                return 2
            n = ctl.delete_watermarks(specs)
            log(f"reset: {n} watermarks deleted")
            if purge:
                lake, hive = make_lake(s), make_hive(s)
                try:
                    for spec in specs:
                        hive.execute(f"DROP TABLE IF EXISTS {table_name(s.hive_db_prefix, spec)}")
                        lake.delete(table_path(s.lake_root, spec))
                        hive.execute(create_table_sql(s.hive_db_prefix, spec, s.hdfs_uri, s.lake_root))
                    ctl.purge_loads(specs)
                finally:
                    hive.close()
                log(f"purged: {len(specs)} tables emptied and recreated")
    finally:
        ctl.close()
    return 0
