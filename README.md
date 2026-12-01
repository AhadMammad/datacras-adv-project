# Advertising source OLTP models

This repository holds the operational (OLTP) **source-system databases** that feed the Databricks
[Advertising lakehouse MVM](https://github.com/databricks-industry-solutions/lakehouse-industry-data-models/tree/main/data-models/advertising/v1/mvm).
It contains conceptual, logical and physical models for PostgreSQL 18.

The MVM is an analytical (Silver-layer) model with 10 domains, 95 tables and 3,760 attributes. This
project reverse-engineers the systems of record that would produce it: six PostgreSQL databases,
each on its own instance and each modelled after the system a real agency runs.

| Database | Plays the role of | Instance | Tables | Columns | `ref` code sets | Enforced FKs* | Soft refs |
|---|---|---|---|---|---|---|---|
| `crm_db` | Salesforce Sales Cloud (CRM) | `pg-crm` :5433 | 17 | 687 | 29 | 92 | 36 |
| `erp_db` | SAP S/4HANA (FI/CO, AP/AR) | `pg-erp` :5434 | 14 | 627 | 14 | 53 | 120 |
| `media_ops_db` | Mediaocean Prisma (media planning and buying) | `pg-media-ops` :5435 | 27 | 1089 | 39 | 172 | 95 |
| `work_mgmt_db` | Adobe Workfront + DAM | `pg-work-mgmt` :5436 | 19 | 756 | 19 | 105 | 95 |
| `adserver_db` | Google CM360 / The Trade Desk | `pg-adserver` :5437 | 9 | 425 | 6 | 11 | 112 |
| `cdp_db` | Customer Data Platform / DMP | `pg-cdp` :5438 | 9 | 349 | 6 | 26 | 41 |

\* Includes FKs to `ref.*` lookup tables.

## Where to start

| You want… | Read |
|---|---|
| The business picture: systems, concepts and relationships | [models/conceptual/conceptual_model.md](models/conceptual/conceptual_model.md) |
| The same picture as diagrams (open in a browser) | [models/conceptual/business_model_explained.html](models/conceptual/business_model_explained.html) |
| Entities, attributes, optionality and relationships per system | [models/logical/](models/logical/) |
| Tables, keys and physical ERDs | `models/physical/<db>/erd.md` and `<db>.dbml` (import into [dbdiagram.io](https://dbdiagram.io)) |
| Deployable DDL | `models/physical/<db>/ddl/*.sql` |
| Every column: type, constraints, description and lineage | [dictionary/](dictionary/) (`data_dictionary.csv` and one Markdown file per database) |
| MVM → OLTP lineage | [mapping/mvm_to_oltp_mapping.csv](mapping/mvm_to_oltp_mapping.csv) |
| Unenforced cross-system references | [mapping/cross_system_refs.csv](mapping/cross_system_refs.csv) |
| Why the models differ from the MVM | [mapping/decision_log.md](mapping/decision_log.md) |

## Conventions (summary)

The full rationale is in the [decision log](mapping/decision_log.md).

- **Keys:** every table has `<table>_id uuid DEFAULT uuidv7()`. All MVM `BIGINT` keys become `uuid`.
- **References:** inside one database, references are enforced FKs (`ON DELETE RESTRICT`). Across
  databases, or to a partitioned table, they are **soft references**: an indexed `uuid` column with
  no constraint, documented in the column comment and in `cross_system_refs.csv`.
- **Code sets:** the MVM's 140 `ENUM-REF-CANDIDATE` columns reference 113 lookup tables in schema
  `ref`. Each has `code`, `label`, `sort_order` and `is_active`, and is seeded from the MVM values.
  The other MVM value lists are `CHECK (col IN (…))`.
- **Strictness:** inferred NOT NULL, regex and range CHECKs, `end >= start` date pairs, and unique
  business keys.
- **Audit:** `created_at`, `created_by`, `updated_at` and `updated_by` on every table, maintained by
  `audit.set_updated()`. Applications identify the acting user with `SET app.actor = '<user>'`.
- **Events:** the six high-volume `adserver_db` tables are range-partitioned by month, with BRIN
  indexes. Run `util.ensure_monthly_partitions()` on a schedule to keep partitions ahead of incoming
  data.
- **Schemas:** each MVM domain is a schema inside the database that owns it (for example,
  `crm_db.client`).

## Deploy and verify

Requirements: Docker, [uv](https://docs.astral.sh/uv/), and Node.js (only for diagram and DBML
validation).

```bash
uv sync                    # install the workspace (advgen + advsim)
uv run advgen build        # regenerate every artifact from source/ + overrides/
uv run pytest              # model coverage tests + simulator offline tests
scripts/verify.sh          # 6 PostgreSQL 18 instances: deploy DDL, check counts, CDC, smoke test
```

`verify.sh` recreates each database and applies `ddl/000`–`095` in order with `ON_ERROR_STOP`. It
then compares the object counts with `models/physical/manifest.json` and runs `tests/smoke/<db>.sql`.
The smoke test inserts one valid row into every table and checks the audit trigger, rejection of
FK and CHECK violations, and monthly partition routing; it rolls everything back. It also checks that
each database has its CDC publication (`<db>_cdc`, `ddl/095`) and runs with `wal_level=logical`.
Pass `--keep` to leave the containers running. If the containers were created before
`wal_level=logical` was added to `docker-compose.yml`, recreate them once with
`docker compose up -d --force-recreate` (the volumes are kept).

To deploy one database to an existing server by hand:

```bash
psql -d postgres -f models/physical/crm_db/ddl/000_database.sql
for f in models/physical/crm_db/ddl/0[1-9]*.sql; do psql -v ON_ERROR_STOP=1 -d crm_db -f "$f"; done
```

The `Makefile` wraps these and the simulator commands below; `make` lists the targets. `make demo`
deploys all six databases, backfills the `tiny` profile, validates and prints row counts. Options are
variables, for example `make backfill PROFILE=medium WORKERS=4` or `make run SPEED=60 DURATION=10m`.

Optional checks on the docs:

```bash
npx -p @dbml/cli dbml2sql --postgres models/physical/crm_db/crm_db.dbml   # DBML parses
npx -p @mermaid-js/mermaid-cli mmdc -i models/logical/crm_db.md -o /tmp/out.md   # ERDs render
```

## Simulating data

`advsim` fills the six databases with fake but realistic, mutually consistent data: an agency with
its staff, cost centers and chart of accounts; clients with brands, contracts, SOWs and rate cards;
publishers and tech partners; audiences; and, month by month, campaigns that flow from brief to
plan, IOs, flights, line items, creative production, ad delivery, client billing, vendor invoices,
payables, payments and reconciliation. Cross-database references (for example
`media_ops_db.campaign.advertiser_id` -> `crm_db.client.advertiser`) always point at rows that exist.

```bash
scripts/verify.sh --keep                                   # databases up, DDL deployed
uv run advsim backfill --profile small --reset             # history from 2026-01-01 until now
uv run advsim validate                                     # soft refs resolve, business invariants hold
uv run advsim stats                                        # row counts per database/table
uv run advsim run --profile small --speed 60               # live activity until Ctrl-C (or --duration 2h)
```

**In Docker.** The `advsim` compose service (opt-in profile `sim`, image built from
[packages/advsim/Dockerfile](packages/advsim/Dockerfile)) runs `advsim serve`: if any database holds
no data it backfills the profile with `--reset`, then streams until stopped. Deploy the DDL first.

```bash
make deploy                              # stops the simulator, recreates the databases
make sim-up PROFILE=small SPEED=60       # backfill if empty, then stream; make sim-logs / sim-down
make stats DOCKER=1                      # any simulator target inside the container
```

**Backfill** builds the world in memory, loads it in foreign-key order with `COPY`, and then writes
ad-server events day by day. Pass `--seed` for reproducible output, `--start`/`--end` for another
window, `--workers N` to load events in parallel processes, and `--dry-run` to build without
writing anything.

**Run** reloads the current state from the databases and then, every second, inserts impressions,
clicks, video and conversion events for live line items. It moves statuses along their lifecycles
(UPDATEs), creates new advertisers, suppliers and campaigns, invoices the previous month, and
deletes rows that real systems delete (draft time entries, expired segment members and similar).
`--speed N` makes N times as much happen per second. **Timestamps are always wall-clock**, so
`created_at`/`updated_at` (set by the audit trigger) stay consistent with what CDC sees.

**Event sampling.** Budgets, spend, pacing and invoices are realistic (millions of dollars), so
storing every impression would mean billions of rows. Each stored event row stands for
`delivery.sample_rate` real events (small: 2,000; medium: 200; large: 1,000). `delivery_pacing`
and `viewability_measurement` carry the real totals, so the event count multiplied by the sample
rate approximately equals the pacing totals.

Measured for 2026-01-01 to 2026-10-28 with the default seed (`large` was not measured):

| Profile | Advertisers | Business rows | Stored event rows |
|---|---|---|---|
| `tiny` | 6 | ~8k | ~30k (tests and demos) |
| `small` | 30 | ~64k | ~2.3M |
| `medium` | 200 | ~475k | ~180M (use `--workers 4`) |
| `large` | 1,000 | ~2.4M (extrapolated) | ~200M (extrapolated; use `--workers 8`) |

**Data-quality noise** is off by default. Turn it on per run (`--dq late_events=0.02 --dq
duplicate_events=0.01 --dq orphan_refs=0.005`) or in a profile; see
[config/advsim/dq.yaml](config/advsim/dq.yaml). Validate a noisy run with
`advsim validate --orphan-tolerance 0.01`.

| File | Controls |
|---|---|
| `config/advsim/profiles/*.yaml` | Volumes, prices (CPM, CTR, CVR), pacing, payment lags, stream rates; `base.yaml` holds the defaults |
| `config/advsim/lifecycles.yaml` | Status state machines: status per date phase (backfill) and transitions and dwell times (stream) |
| `config/advsim/column_rules.yaml` | Per-column overrides for the generic filler (fill rate, fixed values, weighted choices) |
| `config/advsim/dq.yaml` | Data-quality noise rates |

How it works: [packages/advsim](packages/advsim) reads the same intermediate model as `advgen`
(columns, types, CHECKs, code sets, references), so every column of all 95 tables gets a valid
value. A generic filler derives values from column names and constraints, and keeps references
coherent through a row context: a campaign's line items, ads, invoices and events all point at the
same advertiser, brand and campaign. Hand-written scenarios in `src/advsim/scenarios/` set the
values that carry business meaning (keys, names, money, dates, statuses). `uv run pytest -m pg`
runs the end-to-end test against the databases; it **truncates** them.

## Extracting into the lake

`advetl` is the first step of the ETL: it copies the six source databases into a lake as Parquet files on
HDFS, registered as Hive external tables. The lake runs in Docker (compose profile `lake`): an HDFS namenode
and datanode, a Hive 4.0.1 metastore and HiveServer2, and `pg-lake` (port 5439), which holds the metastore
database and `etl_control`, the ETL's state. The design and the decisions behind it are in
[plans/advetl-extract.md](plans/advetl-extract.md).

```bash
make lake-up                 # HDFS + Hive + pg-lake (first start ~1 min; Apple silicon: enable Rosetta in Docker Desktop)
make etl-check               # sources (and model drift), control DB, HDFS, HiveServer2
make etl-init                # control schema, lake directories, 6 Hive databases with 208 tables (idempotent)
make etl-extract             # first run: everything in full; later runs: changed rows only
make etl-status              # recent runs, per-table mode, rows, watermark and lag
make beeline Q='SELECT count(*) FROM raw_crm_db.client__advertiser'
```

Add `DOCKER=1` to run the `etl-*` targets in the advetl container; without it they run on the host and reach
the lake through its published ports. `make etl-extract DB=crm_db TABLE=client.advertiser FULL=1` narrows a run
or forces a full reload; `make etl-plan` shows what a run would do.

**Hue.** `make hue-up` (after `make lake-up`) starts [Hue](https://gethue.com) on http://localhost:8888 (login `admin` / `admin`,
or `HUE_ADMIN_USER` / `HUE_ADMIN_PASSWORD`): a Hive SQL editor and table browser on HiveServer2, and an HDFS
file browser on WebHDFS for the Parquet files under `/warehouse`. Hue keeps its users and saved queries in a
`hue` database in pg-lake. It isn't started by `make lake-up`, because it runs under amd64 emulation on Apple
silicon and needs about 1.5 GB; `make hue-down` stops it. Its configuration is in
[config/lake/hue/](config/lake/hue/).

**Everything at once.** `make pipeline` runs the whole chain in containers. It starts the six sources and the
lake, deploys the source DDL only if a database is missing (existing data is kept), backfills `PROFILE` if a
database is empty, streams live activity for `DURATION` (default `2m`) at `SPEED`, then initializes and runs
the extract for every source table and prints the status. Run again, it keeps the data, so the extract is
incremental. Example: `make pipeline PROFILE=tiny SPEED=60 DURATION=5m`.

**Layout.** One Hive database per source (`raw_crm_db`, ...), one table per source table named
`<schema>__<table>` (`raw_crm_db.client__advertiser`, `raw_crm_db.ref__industry`), partitioned by
`load_date` and `load_id`:
`/warehouse/raw/<db>/<schema>__<table>/load_date=YYYY-MM-DD/load_id=<run>/part-NNNNN.parquet`. Each row also
carries `_load_id`, `_extracted_at` (source snapshot time) and `_source_updated_at`. Types: uuid and text become
STRING, numeric(p,s) DECIMAL(p,s), timestamptz a UTC TIMESTAMP. The primary key is in `TBLPROPERTIES`
(`advetl.primary_key`).

**Loads.** Each run reads every database from one consistent snapshot. A table's first load is full; later
loads read `updated_at > watermark - lookback (10 min)` up to the snapshot time, so raw tables can hold the
same row more than once: deduplicate downstream on the primary key, latest `_source_updated_at`. `ref.*` tables
are reloaded in full on every run. Deletes are not captured (the `<db>_cdc` publications are there for a later
CDC step). A TRUNCATE or redeploy of a source table is detected and forces a full load. A backfill with
`RESET=0` is not: it writes historical `updated_at` values, so follow it with `make etl-extract FULL=1`.

**Failures.** A partition is registered only once its files are complete, and the watermark moves only when
the load is committed. A crashed run is finished or undone by the next one (`ADVETL_FAIL_AT` injects crashes
in tests). One extract runs at a time. `make test-lake` runs the end-to-end tests against the live stack in
separate `test_raw_*` databases.

Settings are in [config/advetl/advetl.yaml](config/advetl/advetl.yaml); every key can be overridden with
`ADVETL_<KEY>` in the environment or `.env`. `make lake-destroy` deletes the lake's data and state but not
the sources.

## Changing the model

Everything under `models/`, `dictionary/` and `mapping/` (apart from the conceptual model and
`decision_log.header.md`) is **generated**. Change the inputs instead, then run `uv run advgen build`:

| File | Controls |
|---|---|
| `overrides/system_mapping.yaml` | Which database owns each MVM domain or subdomain, and the instance ports |
| `overrides/table_rules.yaml` | Business keys (UNIQUE), identifying attributes and the lifecycle status per table |
| `overrides/nullability.yaml` | NOT NULL inference patterns and forced exceptions |
| `overrides/conventions.yaml` | Audit-column mapping, partitioning, range checks, description cleanup |
| `overrides/code_sets.yaml` | Lookup labels and extra code values |
| `overrides/defect_fixes.yaml` | Added columns and corrected MVM descriptions |
| `overrides/type_overrides.yaml` | Explicit PostgreSQL types |

The generator lives in [packages/advgen](packages/advgen/src/advgen): `build.py` builds the intermediate model
and the `emit_*.py` modules write the artifacts. The source MVM is pinned in [source/mvm](source/mvm/SOURCE.md).

## Repository layout

```
packages/advgen/     model generator (MVM + overrides -> DDL, docs, dictionary, mapping)
packages/advsim/     data simulator (backfill + continuous), uses advgen's model
packages/advetl/     ETL step 1: sources -> Parquet on HDFS, registered in Hive
config/advsim/       simulator profiles, lifecycles, column rules, data-quality noise
config/advetl/       ETL defaults; config/lake/: HDFS, Hive and pg-lake configuration
overrides/           model generator inputs
models/ dictionary/ mapping/   generated model artifacts
source/mvm/          pinned Databricks Advertising MVM
scripts/verify.sh    deploy + verify all six databases
plans/               design plans, with notes on how the implementation differs
```
