# ruff: noqa: F811 - fixtures are imported explicitly and then requested by name
from datetime import UTC, datetime, timedelta

from advetl.planner import Watermark, epoch_changed, new_watermark, plan_table
from advetl_fixtures import catalog, event_spec, ref_spec, spec, tiny_spec  # noqa: F401 - pytest fixtures

HI = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)
LB = timedelta(minutes=10)
EPOCH = {"db_oid": 1, "rel_oid": 10, "filenodes": {"t": 100}}


def wm(at=HI - timedelta(hours=1), epoch=EPOCH):
    return Watermark(at, 5, epoch, "h")


def plan(spec, w, epoch=EPOCH, full=False, floor=None):
    return plan_table(spec, w, epoch, force_full=full, lookback=LB, hi=HI, inflight_floor=floor)


def test_ref_tables_are_always_snapshots(ref_spec):
    p = plan(ref_spec, wm())
    assert (p.mode, p.reason, p.window.bounded) == ("snapshot", "ref_table", False)


def test_first_load_and_forced_full(spec):
    assert (plan(spec, None).mode, plan(spec, None).reason) == ("full", "first_load")
    assert plan(spec, wm(), full=True).reason == "--full"


def test_incremental_window(spec):
    p = plan(spec, wm())
    assert (p.mode, p.reason) == ("incremental", "watermark")
    assert p.window.lo == HI - timedelta(hours=1) - LB and p.window.hi == HI and p.window.bounded
    assert p.watermark_new == HI


def test_inflight_writer_holds_the_watermark_back(spec):
    floor = HI - timedelta(minutes=30)
    assert plan(spec, wm(), floor=floor).watermark_new == floor
    assert new_watermark(HI, HI + timedelta(minutes=1)) == HI  # never past the snapshot


def test_epoch_changes(spec):
    assert epoch_changed(None, EPOCH)
    assert epoch_changed(EPOCH, {**EPOCH, "db_oid": 2})  # make deploy
    assert epoch_changed(EPOCH, {**EPOCH, "rel_oid": 11})  # DROP / CREATE
    assert epoch_changed(EPOCH, {**EPOCH, "filenodes": {"t": 101}})  # TRUNCATE
    assert not epoch_changed(EPOCH, {**EPOCH, "filenodes": {"t": 100, "t_2027_01": 7}})  # new partition
    assert not epoch_changed({**EPOCH, "filenodes": {"t": 100, "old": 3}}, EPOCH)  # dropped partition
    assert plan(spec, wm(), epoch={**EPOCH, "filenodes": {"t": 999}}).reason == "epoch_changed"
