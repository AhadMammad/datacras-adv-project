"""advetl command line.

  advetl check       [--db crm_db ...]                       sources (and model drift), control DB, HDFS, HiveServer2
  advetl init        [--db ...] [--recreate TABLE ...]        control schema, lake dirs, Hive databases and tables
  advetl extract     [--db ...] [--table schema.table ...] [--full] [--no-ref] [--lookback 10m] [--workers 4] [--dry-run]
  advetl status      [--db ...] [--runs 10] [--tables]
  advetl reset-state [--db ...] [--table ...] [--purge-data] --yes

Exit codes: 0 ok, 1 some tables failed (extract) or blocked schema changes (init), 2 preflight failed.
"""
from __future__ import annotations

import argparse
import sys

from .settings import load_settings


def settings_from(a):
    return load_settings(lookback=getattr(a, "lookback", None), workers=getattr(a, "workers", None))


def cmd_check(a) -> int:
    from .admin import check
    from .catalog import Catalog
    return check(settings_from(a), Catalog(), a.db)


def cmd_init(a) -> int:
    from .admin import init
    from .catalog import Catalog
    return init(settings_from(a), Catalog(), a.db, a.recreate)


def cmd_extract(a) -> int:
    from .catalog import Catalog
    from .extract import run_extract
    return run_extract(settings_from(a), Catalog(), dbs=a.db, tables=a.table, full=a.full,
                       include_ref=not a.no_ref, dry_run=a.dry_run)


def cmd_status(a) -> int:
    from .status import show
    return show(settings_from(a), a.db, a.runs, a.tables)


def cmd_reset_state(a) -> int:
    from .admin import reset_state
    from .catalog import Catalog
    if not a.yes:
        sys.exit("reset-state forgets watermarks (and with --purge-data deletes lake data); pass --yes")
    return reset_state(settings_from(a), Catalog(), a.db, a.table, a.purge_data)


def main() -> None:
    p = argparse.ArgumentParser(prog="advetl", description="Extract the advertising source databases into the lake.")
    sub = p.add_subparsers(dest="command", required=True)

    def scoped(name: str, help: str, tables: bool = True):
        sp = sub.add_parser(name, help=help)
        sp.add_argument("--db", action="append", help="limit to these source databases")
        if tables:
            sp.add_argument("--table", action="append", help="table, schema.table or db.schema.table")
        return sp

    c = scoped("check", "check sources, model drift, control DB, HDFS and HiveServer2", tables=False)
    c.set_defaults(func=cmd_check)

    i = scoped("init", "create the control schema, lake directories and Hive tables (idempotent)", tables=False)
    i.add_argument("--recreate", action="append", metavar="TABLE",
                   help="drop and recreate the Hive table (data stays), re-adding its committed partitions")
    i.set_defaults(func=cmd_init)

    e = scoped("extract", "extract changed rows (full on first load) into new Hive partitions")
    e.add_argument("--full", action="store_true", help="full load instead of incremental")
    e.add_argument("--no-ref", action="store_true", help="skip the ref.* code-set tables")
    e.add_argument("--lookback", help="re-read window before the watermark, e.g. 10m")
    e.add_argument("--workers", type=int, help="parallel table extracts")
    e.add_argument("--dry-run", action="store_true", help="show the plan per table, write nothing")
    e.set_defaults(func=cmd_extract)

    s = scoped("status", "recent runs and per-table load status", tables=False)
    s.add_argument("--runs", type=int, default=10)
    s.add_argument("--tables", action="store_true", help="one line per table")
    s.set_defaults(func=cmd_status)

    r = scoped("reset-state", "forget watermarks so the next extract is full")
    r.add_argument("--purge-data", action="store_true", help="also delete the extracted data and partitions")
    r.add_argument("--yes", action="store_true")
    r.set_defaults(func=cmd_reset_state)

    a = p.parse_args()
    sys.exit(a.func(a))


if __name__ == "__main__":
    main()
