# ruff: noqa: F811 - fixtures are imported explicitly and then requested by name
from dataclasses import replace
from datetime import date

from advetl.admin import appended_columns
from advetl.catalog import ColumnSpec
from advetl.hive import (
    add_partition_sql,
    comment,
    create_table_sql,
    drop_partition_sql,
    lit,
    q,
)
from advetl_fixtures import catalog, event_spec, ref_spec, spec, tiny_spec  # noqa: F401 - pytest fixtures

ROOT, URI = "/warehouse/raw", "hdfs://namenode:8020"


def test_literals_use_backslash_escapes():
    # Hive reads 'it''s' as two adjacent literals ("its"); a backslash keeps the quote.
    assert lit("it's") == r"'it\'s'"
    assert lit("a\\b") == r"'a\\b'"
    assert lit("line1\nline2\t x") == "'line1 line2 x'"


def test_identifiers_are_quoted():
    assert q("format") == "`format`" and q("a`b") == "`a``b`"


def test_comment_is_capped():
    assert len(comment("x" * 5000)) == 4002  # 4000 characters + quotes


def test_create_table(spec):
    ddl = create_table_sql("raw_", spec, URI, ROOT)
    assert ddl.startswith("CREATE EXTERNAL TABLE IF NOT EXISTS `raw_crm_db`.`client__advertiser` (")
    assert "`advertiser_id` STRING COMMENT" in ddl
    assert "`_extracted_at` TIMESTAMP COMMENT" in ddl
    assert "PARTITIONED BY (`load_date` DATE COMMENT 'UTC date of the extract run', `load_id` STRING" in ddl
    assert "STORED AS PARQUET\nLOCATION 'hdfs://namenode:8020/warehouse/raw/crm_db/client__advertiser'" in ddl
    for prop in ("'discover.partitions'='false'", "'advetl.primary_key'='advertiser_id'",
                 f"'advetl.schema_hash'='{spec.schema_hash}'", "'advetl.load_mode'='incremental'"):
        assert prop in ddl


def test_keyword_columns_are_quoted(catalog):
    cols = {c.name for s in catalog.specs for c in s.columns}
    assert {"format", "position", "location"} & cols
    for s in catalog.specs:
        ddl = create_table_sql("raw_", s, URI, ROOT)
        for c in s.columns:
            assert f"  `{c.name}` " in ddl


def test_ref_and_event_tables(ref_spec, event_spec):
    assert "'advetl.load_mode'='snapshot'" in create_table_sql("raw_", ref_spec, URI, ROOT)
    assert "'advetl.primary_key'='impression_event_id,impression_timestamp'" in \
        create_table_sql("raw_", event_spec, URI, ROOT)


def test_partition_sql(spec):
    add = add_partition_sql("raw_", spec, date(2026, 11, 19), "L-1", URI + "/x")
    assert add == ("ALTER TABLE `raw_crm_db`.`client__advertiser` ADD IF NOT EXISTS PARTITION "
                   "(`load_date`='2026-11-19', `load_id`='L-1') LOCATION 'hdfs://namenode:8020/x'")
    assert drop_partition_sql("raw_", spec, date(2026, 11, 19), "L-1").endswith(
        "DROP IF EXISTS PARTITION (`load_date`='2026-11-19', `load_id`='L-1')")


def test_schema_drift_detection(tiny_spec):
    existing = [("id", "STRING"), ("name", "STRING"), ("ccy", "STRING"), ("n", "INT"), ("big", "BIGINT"),
                ("flag", "BOOLEAN"), ("amount", "DECIMAL(18,2)"), ("day", "DATE"), ("updated_at", "TIMESTAMP"),
                ("_load_id", "STRING"), ("_extracted_at", "TIMESTAMP"), ("_source_updated_at", "TIMESTAMP")]
    grown = replace(tiny_spec, columns=tiny_spec.columns + (ColumnSpec("extra", "text", True, "", False),))
    assert appended_columns(existing, grown) == ["extra"]
    assert appended_columns(existing, tiny_spec) is None  # nothing new
    retyped = replace(tiny_spec, columns=(replace(tiny_spec.columns[0], pg_type="integer"),) + tiny_spec.columns[1:]
                      + (ColumnSpec("extra", "text", True, "", False),))
    assert appended_columns(existing, retyped) is None  # a changed type needs --recreate
