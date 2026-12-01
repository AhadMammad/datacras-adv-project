"""The advgen model matches the deployed databases, and the reset guard sees every table's storage. Read-only."""
# ruff: noqa: F811 - fixtures are imported explicitly and then requested by name
import pytest
from advetl.catalog import diff_live
from advetl.settings import load_settings
from advetl.source import DbSnapshot, connect
from advetl_fixtures import catalog, event_spec, ref_spec, spec, tiny_spec  # noqa: F401 - pytest fixtures

pytestmark = pytest.mark.pg
DBS = ["crm_db", "erp_db", "media_ops_db", "work_mgmt_db", "adserver_db", "cdp_db"]


def reachable(db: str) -> str:
    try:
        with connect(load_settings().source_urls[db], connect_timeout=3):
            return ""
    except Exception as e:  # noqa: BLE001
        return str(e).strip().splitlines()[0]


@pytest.mark.parametrize("db", DBS)
def test_model_matches_live_catalog(catalog, db):
    if err := reachable(db):
        pytest.skip(f"{db} not reachable: {err}")
    with connect(load_settings().source_urls[db]) as c:
        assert diff_live(c, catalog.tables([db])) == []


def test_epochs_cover_plain_and_partitioned_tables(catalog):
    if err := reachable("adserver_db"):
        pytest.skip(err)
    specs = catalog.tables(["adserver_db"])
    with DbSnapshot("adserver_db", load_settings().source_urls["adserver_db"]) as snap:
        epochs = snap.epochs(specs)
    for sp in specs:
        epoch, _ = epochs[sp.key]
        assert epoch["rel_oid"] and epoch["filenodes"], sp.key  # a plain table is its own leaf
        if sp.partition_key:
            assert len(epoch["filenodes"]) > 1, sp.key
