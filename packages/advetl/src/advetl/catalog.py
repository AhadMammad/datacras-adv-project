"""The tables to extract, from the advgen model: 95 business tables plus the ref.* code sets."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from functools import cached_property

from advgen.build import build_model
from advgen.emit_sql import column_comment
from advgen.model import Model, System, Table

from .types import RESERVED, map_pg_type

CHANGE_COLUMN = "updated_at"


@dataclass(frozen=True)
class ColumnSpec:
    name: str
    pg_type: str
    nullable: bool
    comment: str
    is_pk: bool


@dataclass(frozen=True)
class TableSpec:
    db: str
    schema: str
    name: str
    description: str
    columns: tuple[ColumnSpec, ...]
    pk: tuple[str, ...]
    partition_key: str | None
    is_ref: bool
    change_column: str = CHANGE_COLUMN

    @property
    def key(self) -> str:
        return f"{self.db}.{self.schema}.{self.name}"

    @property
    def fqn(self) -> str:
        return f"{self.schema}.{self.name}"

    @property
    def hive_table(self) -> str:
        return f"{self.schema}__{self.name}"

    @property
    def load_mode(self) -> str:
        return "snapshot" if self.is_ref else "incremental"

    @cached_property
    def schema_hash(self) -> str:
        sig = "|".join(f"{c.name}:{c.pg_type}" for c in self.columns)
        return hashlib.sha256(sig.encode()).hexdigest()[:16]


def table_spec(system: System, t: Table) -> TableSpec:
    is_ref = t.origin == "code_set"
    cols = tuple(ColumnSpec(c.name, c.pg_type, c.nullable, c.description if is_ref else column_comment(c), c.is_pk)
                 for c in t.columns)
    pk = ("code",) if is_ref else tuple(t.pk_columns)
    return TableSpec(system.database, t.schema, t.name, t.description, cols, pk, t.partition_key, is_ref)


def validate(spec: TableSpec) -> None:
    names = [c.name for c in spec.columns]
    for c in spec.columns:
        map_pg_type(c.pg_type)  # raises UnsupportedType
    if clash := RESERVED & set(names):
        raise ValueError(f"{spec.key}: columns {sorted(clash)} clash with advetl's own columns")
    if spec.change_column not in names:
        raise ValueError(f"{spec.key}: no change column {spec.change_column!r}")


class Catalog:
    def __init__(self, model: Model | None = None) -> None:
        self.model = model or build_model()
        self.systems: dict[str, System] = {s.database: s for s in self.model.systems.values()}
        self.specs: list[TableSpec] = []
        for s in self.systems.values():
            self.specs += [table_spec(s, t) for t in s.tables]
            self.specs += [table_spec(s, t) for t in s.ref_tables()]
        for spec in self.specs:
            validate(spec)
        self.by_key = {s.key: s for s in self.specs}

    def tables(self, dbs: list[str] | None = None, names: list[str] | None = None,
               include_ref: bool = True) -> list[TableSpec]:
        """Filter by database and by `table`, `schema.table` or `db.schema.table`."""
        if dbs and (unknown := set(dbs) - set(self.systems)):
            raise SystemExit(f"unknown database(s) {sorted(unknown)}; known: {', '.join(self.systems)}")
        out = [s for s in self.specs if (not dbs or s.db in dbs) and (include_ref or not s.is_ref)]
        if names:
            wanted = set(names)
            out = [s for s in out if {s.name, s.fqn, s.key} & wanted]
            if not out:
                raise SystemExit(f"no table matches {sorted(wanted)}")
        return out


# ------------------------------------------------------------------ live catalog comparison
LIVE_COLUMNS = """
SELECT n.nspname, c.relname, a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
       coalesce(a.attnum = ANY (pk.conkey), false)
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_constraint pk ON pk.conrelid = c.oid AND pk.contype = 'p'
WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition
  AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'audit', 'util') AND n.nspname NOT LIKE 'pg_toast%'
ORDER BY n.nspname, c.relname, a.attnum
"""


def normalize_pg_type(t: str) -> str:
    t = t.replace("timestamp with time zone", "timestamptz")
    return re.sub(r"^character\((\d+)\)$", r"char(\1)", t)


def live_columns(conn) -> dict[str, list[tuple[str, str, bool, bool]]]:
    out: dict[str, list] = {}
    for schema, table, col, ty, nullable, is_pk in conn.execute(LIVE_COLUMNS).fetchall():
        out.setdefault(f"{schema}.{table}", []).append((col, normalize_pg_type(ty), nullable, is_pk))
    return out


def diff_live(conn, specs: list[TableSpec]) -> list[str]:
    """Differences between the model and one live database (tables, column order, types, nullability, PK)."""
    live = live_columns(conn)
    problems = []
    model = {s.fqn: s for s in specs}
    for fqn in sorted(set(live) - set(model)):
        problems.append(f"{fqn}: in the database, not in the model")
    for fqn, spec in model.items():
        if fqn not in live:
            problems.append(f"{fqn}: in the model, not in the database")
            continue
        want = [(c.name, c.pg_type, c.nullable, c.name in spec.pk) for c in spec.columns]
        if want != live[fqn]:
            diffs = [f"{w} != {g}" for w, g in zip(want, live[fqn]) if w != g][:3]
            if len(want) != len(live[fqn]):
                diffs.insert(0, f"{len(want)} columns in the model, {len(live[fqn])} live")
            problems.append(f"{fqn}: " + "; ".join(diffs))
    return problems
