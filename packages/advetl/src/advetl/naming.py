"""Hive names, lake paths and load ids."""
from __future__ import annotations

from datetime import date, datetime


def hive_db(prefix: str, db: str) -> str:
    return f"{prefix}{db}"


def db_path(root: str, db: str) -> str:
    return f"{root}/{db}"


def table_path(root: str, spec) -> str:
    return f"{db_path(root, spec.db)}/{spec.hive_table}"


def partition_path(root: str, spec, load_date: date, load_id: str) -> str:
    return f"{table_path(root, spec)}/load_date={load_date:%Y-%m-%d}/load_id={load_id}"


def staging_path(staging_root: str, load_id: str, spec) -> str:
    """Outside every database and table location, so Hive never sees half-written files."""
    return f"{staging_root}/{load_id}/{spec.db}/{spec.hive_table}"


def make_load_id(run_id: int, started: datetime) -> str:
    """Sorts by start time and stays unique even if the control database is recreated."""
    return f"{started:%Y%m%dT%H%M%SZ}-{run_id}"
