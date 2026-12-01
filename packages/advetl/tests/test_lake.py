"""End-to-end against the sources and the lake stack (make lake-up). Needs source data (e.g. make demo).

Isolated from real loads: Hive databases test_raw_*, HDFS root /warehouse/test/raw, control schema etl_test;
all three are removed afterwards. Touches source rows only with no-op updates (the trigger bumps updated_at).
"""
import os
import subprocess
import sys

import pytest
from advetl.catalog import Catalog
from advetl.control import ControlDB
from advetl.extract import make_hive, make_lake, run_extract
from advetl.hive import q, table_name
from advetl.settings import load_settings
from advetl.source import connect

pytestmark = pytest.mark.lake
DBS = ["cdp_db", "crm_db"]
TOUCH = "advertiser"


@pytest.fixture(scope="module")
def env():
    s = load_settings(hive_db_prefix="test_raw_", lake_root="/warehouse/test/raw", control_schema="etl_test",
                      workers=4)
    ok, msg = make_lake(s).writable()
    if not ok:
        pytest.skip(f"lake not reachable: {msg}")
    cat = Catalog()
    os.environ.update({"ADVETL_HIVE_DB_PREFIX": "test_raw_", "ADVETL_LAKE_ROOT": "/warehouse/test/raw",
                       "ADVETL_CONTROL_SCHEMA": "etl_test"})  # for the subprocess runs
    yield s, cat
    hive = make_hive(s)
    for db in DBS:
        hive.execute(f"DROP DATABASE IF EXISTS {q('test_raw_' + db)} CASCADE")
    hive.close()
    make_lake(s).delete("/warehouse/test")
    ctl = ControlDB(s.control_url, s.control_schema)
    ctl.drop_schema()
    ctl.close()


def cli(*args, fail_at=None) -> int:
    env = dict(os.environ, **({"ADVETL_FAIL_AT": fail_at} if fail_at else {}))
    return subprocess.run([sys.executable, "-m", "advetl.cli", *args], env=env, capture_output=True, check=False).returncode


def hive_counts(s, specs) -> dict[str, int]:
    hive = make_hive(s)
    out = {}
    for i in range(0, len(specs), 8):  # Tez caps counters per query
        union = " UNION ALL ".join(f"SELECT '{sp.key}', count(*) FROM {table_name(s.hive_db_prefix, sp)}"
                                   for sp in specs[i:i + 8])
        out.update(dict(hive.query(union)))
    hive.close()
    return out


def pg_count(s, sp) -> int:
    with connect(s.source_urls[sp.db]) as c:
        return c.execute(f'SELECT count(*) FROM "{sp.schema}"."{sp.name}"').fetchone()[0]


def touch(s, n: int) -> None:
    with connect(s.source_urls["crm_db"]) as c:
        c.execute(f"UPDATE client.{TOUCH} SET updated_by = updated_by WHERE advertiser_id IN "
                  f"(SELECT advertiser_id FROM client.{TOUCH} ORDER BY advertiser_id LIMIT {n})")


def latest(s, table: str) -> dict:
    ctl = ControlDB(s.control_url, s.control_schema)
    row = ctl._exec("SELECT * FROM table_load WHERE source_table = %s ORDER BY load_pk DESC LIMIT 1", (table,))[0]
    ctl.close()
    return row


def test_init_is_idempotent(env):
    assert cli("init", "--db", "cdp_db", "--db", "crm_db") == 0
    assert cli("init", "--db", "cdp_db", "--db", "crm_db") == 0


def test_full_extract_matches_postgres(env):
    s, cat = env
    assert run_extract(s, cat, dbs=DBS) == 0
    specs = cat.tables(DBS, include_ref=False)
    hv = hive_counts(s, specs)
    assert {sp.key: hv[sp.key] for sp in specs} == {sp.key: pg_count(s, sp) for sp in specs}


def test_incremental_lands_only_changed_rows(env):
    s, cat = env
    touch(s, 3)
    assert run_extract(s, cat, dbs=["crm_db"], tables=[f"client.{TOUCH}"]) == 0
    row = latest(s, TOUCH)
    assert row["mode"] == "incremental" and row["status"] == "committed"
    assert 3 <= row["rows"] <= pg_count(s, cat.by_key[f"crm_db.client.{TOUCH}"])  # lookback may re-read a few


@pytest.mark.parametrize("point,outcome", [("after_upload", "rolled_back"), ("after_rename", "committed"),
                                           ("after_register", "committed")])
def test_crash_recovery(env, point, outcome):
    s, _ = env
    touch(s, 2)
    assert cli("extract", "--table", f"client.{TOUCH}", fail_at=point) == 97
    crashed = latest(s, TOUCH)
    assert crashed["status"] in ("running", "written", "registered")
    assert cli("extract", "--table", f"client.{TOUCH}") == 0
    ctl = ControlDB(s.control_url, s.control_schema)
    status = ctl._exec("SELECT status FROM table_load WHERE load_pk = %s", (crashed["load_pk"],))[0]["status"]
    ctl.close()
    assert status == outcome
    hive = make_hive(s)
    parts = hive.query(f"SHOW PARTITIONS {q('test_raw_crm_db')}.{q('client__' + TOUCH)}")
    hive.close()
    assert len(parts) == len({p[0] for p in parts})
    assert any(crashed["staging_path"].split("/")[5] in p[0] for p in parts) == (outcome == "committed")


def test_truncate_forces_full_load(env):
    s, cat = env
    with connect(s.source_urls["cdp_db"]) as c:
        c.execute("CREATE TEMP TABLE keep AS SELECT * FROM audience.persona")
        c.execute("TRUNCATE audience.persona")
        c.execute("INSERT INTO audience.persona SELECT * FROM keep")
    assert run_extract(s, cat, dbs=["cdp_db"], tables=["audience.persona"]) == 0
    row = latest(s, "persona")
    assert (row["mode"], row["mode_reason"]) == ("full", "epoch_changed")


def test_concurrent_extract_is_refused(env):
    s, _ = env
    ctl = ControlDB(s.control_url, s.control_schema)
    with ctl.lock() as got:
        assert got
        assert cli("extract", "--db", "cdp_db") == 2
    ctl.close()
