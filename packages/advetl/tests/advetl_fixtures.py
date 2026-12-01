"""Shared fixtures. Not named conftest.py: advsim's tests import their conftest by module name."""
from dataclasses import replace

import pytest
from advetl.catalog import Catalog


@pytest.fixture(scope="session")
def catalog():
    return Catalog()


@pytest.fixture(scope="session")
def spec(catalog):
    """A business table with every interesting type (decimal, char, timestamptz, boolean, date)."""
    return catalog.by_key["crm_db.client.advertiser"]


@pytest.fixture(scope="session")
def event_spec(catalog):
    return catalog.by_key["adserver_db.performance.impression_event"]


@pytest.fixture(scope="session")
def ref_spec(catalog):
    return next(s for s in catalog.specs if s.is_ref and s.db == "crm_db")


@pytest.fixture
def tiny_spec(spec):
    """Small synthetic spec: one column per mapped type, plus updated_at."""
    from advetl.catalog import ColumnSpec
    cols = (ColumnSpec("id", "uuid", False, "", True), ColumnSpec("name", "text", True, "", False),
            ColumnSpec("ccy", "char(3)", True, "", False), ColumnSpec("n", "integer", True, "", False),
            ColumnSpec("big", "bigint", True, "", False), ColumnSpec("flag", "boolean", True, "", False),
            ColumnSpec("amount", "numeric(18,2)", True, "", False), ColumnSpec("day", "date", True, "", False),
            ColumnSpec("updated_at", "timestamptz", False, "", False))
    return replace(spec, columns=cols, pk=("id",))
