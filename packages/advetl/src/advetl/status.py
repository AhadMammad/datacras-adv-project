"""advetl status: recent runs and, per table, the latest load and watermark."""
from __future__ import annotations

from collections import Counter

from .control import ControlDB
from .settings import Settings


def fmt_bytes(n: int | None) -> str:
    n = n or 0
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return str(n)


def show(s: Settings, dbs: list[str] | None, runs: int, tables: bool) -> int:
    ctl = ControlDB(s.control_url, s.control_schema)
    try:
        ctl.migrate()
        print("== recent runs")
        for r in ctl.recent_runs(runs):
            took = str(r["took"]).split(".")[0] if r["took"] else "running"
            print(f"   {r['load_id'] or r['run_id']!s:24s} {r['status']:9s} {took:>9s}  ok={r['tables_ok'] or 0:<4}"
                  f" failed={r['tables_failed'] or 0:<3} rows={r['rows_total'] or 0:>12,} {fmt_bytes(r['bytes_total']):>8s}"
                  + (f"  {r['error'][:80]}" if r["error"] else ""))
        rows = ctl.table_status(dbs)
        print(f"== tables: {len(rows)} with loads; latest status " +
              ", ".join(f"{k}={v}" for k, v in sorted(Counter(r["status"] for r in rows).items())))
        if tables:
            for r in rows:
                wm = f"{r['watermark']:%Y-%m-%d %H:%M:%S}" if r["watermark"] else "-"
                lag = str(r["lag"]).split(".")[0] if r["lag"] else "-"
                print(f"   {r['source_db']}.{r['source_schema']}.{r['source_table']:40s} {r['mode']:11s} {r['status']:10s}"
                      f" rows={r['rows'] or 0:>10,} wm={wm} lag={lag}" + (f"  {r['error'][:60]}" if r["error"] else ""))
    finally:
        ctl.close()
    return 0
