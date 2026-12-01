"""Decides, per table, how this run loads it and which window of rows it reads. Pure functions."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class Window:
    lo: datetime | None  # exclusive; None = no lower bound
    hi: datetime  # inclusive; snapshot time
    bounded: bool  # False: read every visible row (full / snapshot)


@dataclass(frozen=True)
class Watermark:
    watermark: datetime
    last_load_pk: int
    source_epoch: dict
    schema_hash: str


@dataclass(frozen=True)
class LoadPlan:
    spec: object
    mode: str  # full | incremental | snapshot
    reason: str  # ref_table | --full | first_load | epoch_changed | watermark
    window: Window
    watermark_new: datetime


def epoch_changed(old: dict | None, new: dict) -> bool:
    """The table was recreated or truncated since the watermark was taken.

    A redeploy changes the database OID, a DROP/CREATE the relation OID, a TRUNCATE the filenode of every
    leaf that existed before. New or dropped partitions alone are no reason for a full load.
    """
    if not old:
        return True
    if old.get("db_oid") != new.get("db_oid") or old.get("rel_oid") != new.get("rel_oid"):
        return True
    before, now = old.get("filenodes", {}), new.get("filenodes", {})
    return any(leaf in now and now[leaf] != node for leaf, node in before.items())


def new_watermark(hi: datetime, inflight_floor: datetime | None) -> datetime:
    """The snapshot time, held back to the start of the oldest transaction still writing at snapshot time.

    Trigger and default timestamps of that transaction are >= its start, so its rows cannot commit behind
    the watermark. It may move the watermark backwards; that only widens the next window.
    """
    return min(hi, inflight_floor) if inflight_floor else hi


def plan_table(spec, wm: Watermark | None, epoch_now: dict, *, force_full: bool, lookback: timedelta,
               hi: datetime, inflight_floor: datetime | None) -> LoadPlan:
    wm_new = new_watermark(hi, inflight_floor)
    full = Window(None, hi, bounded=False)
    if spec.is_ref:
        return LoadPlan(spec, "snapshot", "ref_table", full, wm_new)
    if force_full:
        return LoadPlan(spec, "full", "--full", full, wm_new)
    if wm is None:
        return LoadPlan(spec, "full", "first_load", full, wm_new)
    if epoch_changed(wm.source_epoch, epoch_now):
        return LoadPlan(spec, "full", "epoch_changed", full, wm_new)
    return LoadPlan(spec, "incremental", "watermark", Window(wm.watermark - lookback, hi, bounded=True), wm_new)
