# ruff: noqa: F811 - fixtures are imported explicitly and then requested by name
from collections import Counter

import pytest
from advetl.catalog import normalize_pg_type
from advetl.types import RESERVED
from advetl_fixtures import catalog, event_spec, ref_spec, spec, tiny_spec  # noqa: F401 - pytest fixtures
from advgen.model import REF_TABLE_COLUMNS


def test_every_table_is_extracted(catalog):
    assert len([s for s in catalog.specs if not s.is_ref]) == 95
    assert len([s for s in catalog.specs if s.is_ref]) == 113


def test_hive_names_unique_per_database(catalog):
    dup = [k for k, n in Counter((s.db, s.hive_table) for s in catalog.specs).items() if n > 1]
    assert not dup


def test_change_column_and_no_name_clash(catalog):
    for s in catalog.specs:
        names = {c.name for c in s.columns}
        assert s.change_column in names, s.key
        assert not names & RESERVED, s.key


def test_ref_specs_follow_the_shared_column_list(ref_spec):
    assert [(c.name, c.pg_type, c.nullable) for c in ref_spec.columns] == [(n, t, nl) for n, t, nl, _, _ in REF_TABLE_COLUMNS]
    assert ref_spec.pk == ("code",) and ref_spec.load_mode == "snapshot"


def test_partitioned_event_table_pk_includes_partition_key(event_spec):
    assert event_spec.partition_key == "impression_timestamp"
    assert event_spec.pk == ("impression_event_id", "impression_timestamp")


def test_schema_hash_is_stable_and_type_sensitive(spec):
    from dataclasses import replace
    assert spec.schema_hash == replace(spec).schema_hash
    changed = replace(spec, columns=(replace(spec.columns[0], pg_type="integer"),) + spec.columns[1:])
    assert changed.schema_hash != spec.schema_hash


def test_filters(catalog):
    assert {s.db for s in catalog.tables(["cdp_db"])} == {"cdp_db"}
    assert [s.key for s in catalog.tables(names=["client.advertiser"])] == ["crm_db.client.advertiser"]
    assert all(not s.is_ref for s in catalog.tables(include_ref=False))
    with pytest.raises(SystemExit):
        catalog.tables(["nope_db"])


@pytest.mark.parametrize("raw,norm", [("timestamp with time zone", "timestamptz"), ("character(3)", "char(3)"),
                                      ("numeric(18,2)", "numeric(18,2)"), ("text", "text")])
def test_normalize_pg_type(raw, norm):
    assert normalize_pg_type(raw) == norm
