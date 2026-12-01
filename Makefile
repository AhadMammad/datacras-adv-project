# Entry points for the advertising source-OLTP project.
# `make` lists the targets. Override the variables below on the command line, e.g.
#   make backfill PROFILE=medium WORKERS=4 DQ="late_events=0.02 orphan_refs=0.005"
#   make run SPEED=60 DURATION=10m
#   make psql DB=media_ops_db
#   make stats DOCKER=1                 (simulator targets inside the advsim container)
#   make sim-up PROFILE=tiny SPEED=60   (containerised backfill-then-stream)
#   make lake-up etl-init etl-extract   (lake: HDFS + Hive, then extract the sources into it)
#   make etl-extract DB=crm_db FULL=1   (full reload of one database)
#   make pipeline PROFILE=tiny SPEED=60 (everything in containers: services, simulation, ETL of all tables)

SHELL := /bin/bash
.DEFAULT_GOAL := help

# Simulator profile: tiny | small | medium | large (config/advsim/profiles/)
PROFILE ?= small
# Backfill window and reproducibility; empty means the profile default
START ?=
END ?= now
SEED ?=
WORKERS ?= 1
# 1 truncates every source table before a backfill; 0 appends
RESET ?= 1
# Data-quality noise, space-separated KEY=VALUE pairs (config/advsim/dq.yaml)
DQ ?=
# Live run: activity multiplier and stop time (90s, 30m, 2h; empty runs until Ctrl-C)
SPEED ?= 1
DURATION ?=
# Live streaming time of `make pipeline` (DURATION wins when set)
PIPELINE_DURATION ?= 2m
# Allowed share of dangling soft references for `make validate`
ORPHAN_TOLERANCE ?= 0.0
# Target database(s) for `make psql` (one) and `make reset` (empty means all)
DB ?=
# 1 runs the simulator (backfill ... stats) and ETL (etl-*) targets in their containers instead of on the host
DOCKER ?= 0
# ETL: tables (schema.table, space-separated), FULL=1 for a full reload, lookback and parallelism overrides
TABLE ?=
FULL ?= 0
LOOKBACK ?=
ETL_WORKERS ?=
# make beeline Q='SHOW DATABASES' (empty: interactive); make hdfs-ls HDFS_PATH=/warehouse/raw/crm_db
Q ?=
HDFS_PATH ?= /warehouse/raw

DBS := crm_db erp_db media_ops_db work_mgmt_db adserver_db cdp_db
SVC_crm_db := pg-crm
SVC_erp_db := pg-erp
SVC_media_ops_db := pg-media-ops
SVC_work_mgmt_db := pg-work-mgmt
SVC_adserver_db := pg-adserver
SVC_cdp_db := pg-cdp

# Compose commands that must also see the opt-in services (advsim; lake + advetl)
COMPOSE_ALL := docker compose --profile sim --profile lake
LAKE := docker compose --profile lake
LAKE_SVCS := pg-lake namenode datanode hive-metastore hiveserver2
ifeq ($(DOCKER),1)
ADVSIM := docker compose run --rm --build advsim
# --no-deps: `run --build` would rebuild and recreate the lake containers it depends on (make lake-up first)
ADVETL := $(LAKE) run --rm --no-deps --build advetl
else
ADVSIM := uv run advsim
ADVETL := uv run advetl
endif
# make pipeline always runs in the containers; services are started first, hence --no-deps
SIM_RUN := docker compose run --rm --no-deps --build advsim
ETL_RUN := $(LAKE) run --rm --no-deps --build advetl
opt = $(if $(2),$(1) $(2))
SIM_ARGS = --profile $(PROFILE) $(call opt,--seed,$(SEED)) $(foreach d,$(DQ),--dq $(d))
BACKFILL_ARGS = $(SIM_ARGS) --end $(END) --workers $(WORKERS) $(call opt,--start,$(START)) \
	$(if $(filter 1,$(RESET)),--reset)
SERVE_ARGS = $(SIM_ARGS) --speed $(SPEED) --workers $(WORKERS)
DB_ARGS = $(foreach d,$(DB),--db $(d))
ETL_ARGS = $(DB_ARGS) $(foreach t,$(TABLE),--table $(t)) $(if $(filter 1,$(FULL)),--full) \
	$(call opt,--lookback,$(LOOKBACK)) $(call opt,--workers,$(ETL_WORKERS))

.PHONY: help install build test test-pg lint up down recreate status deploy psql \
	backfill dry-run run reset validate stats demo destroy clean \
	sim-build sim-up sim-down sim-logs sim-shell test-lake \
	lake-up lake-down lake-status lake-destroy etl-build etl-check etl-init etl-extract etl-plan \
	etl-status etl-reset beeline hdfs-ls pipeline hue-up hue-down hue-logs ui

help: ## List targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-z-]+:.*## / {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@echo
	@echo "Variables: PROFILE=$(PROFILE) START=$(START) END=$(END) SEED=$(SEED) WORKERS=$(WORKERS) RESET=$(RESET)"
	@echo "           DQ=$(DQ) SPEED=$(SPEED) DURATION=$(DURATION) ORPHAN_TOLERANCE=$(ORPHAN_TOLERANCE) DB=$(DB)"
	@echo "           DOCKER=$(DOCKER) TABLE=$(TABLE) FULL=$(FULL) LOOKBACK=$(LOOKBACK) ETL_WORKERS=$(ETL_WORKERS)"

# --- workspace -------------------------------------------------------------

install: ## Install the uv workspace (advgen + advsim + advetl + dev tools)
	uv sync

build: ## Regenerate models/, dictionary/, mapping/ from source/ + overrides/
	uv run advgen build

test: ## Offline tests (model coverage, simulator, ETL)
	uv run pytest

test-pg: ## End-to-end simulator test against the databases (TRUNCATES them)
	uv run pytest -m pg

test-lake: ## End-to-end ETL test against the sources and the lake (make lake-up; isolated test_raw_* data)
	uv run pytest -m lake

lint: ## Ruff lint of packages/ and tests/
	uvx ruff check packages tests

# --- databases -------------------------------------------------------------

up: ## Start the six PostgreSQL instances
	docker compose up -d --wait

down: ## Stop the instances and the simulator (data volumes are kept)
	$(COMPOSE_ALL) down

recreate: ## Recreate the containers, e.g. after changing docker-compose.yml (volumes kept)
	docker compose up -d --force-recreate --wait

status: ## Show the containers and their health
	$(COMPOSE_ALL) ps

deploy: sim-down ## Stop the simulator, drop and recreate all six databases from the DDL, verify them
	scripts/verify.sh --keep

psql: ## Open psql on one database: make psql DB=crm_db
	@$(if $(filter $(DB),$(DBS)),,echo "DB must be one of: $(DBS)" >&2; exit 2)
	docker compose exec $(SVC_$(DB)) psql -U postgres -d $(DB)

destroy: ## Stop everything and DELETE the data volumes
	$(COMPOSE_ALL) down -v

# --- simulator -------------------------------------------------------------

backfill: ## Generate and load history (truncates first unless RESET=0)
	$(ADVSIM) backfill $(BACKFILL_ARGS)
	@echo "lake already loaded? historical updated_at values are invisible to incremental extracts: make etl-extract FULL=1"

dry-run: ## Build the backfill world in memory without writing anything
	$(ADVSIM) backfill $(BACKFILL_ARGS) --dry-run

run: ## Live simulation until Ctrl-C or DURATION
	$(ADVSIM) run $(SIM_ARGS) --speed $(SPEED) $(call opt,--duration,$(DURATION))

reset: ## Truncate source tables (all, or DB="crm_db erp_db"); ref code sets are kept
	$(ADVSIM) reset $(foreach d,$(DB),--db $(d))

validate: ## Check cross-database references and business invariants
	$(ADVSIM) validate --orphan-tolerance $(ORPHAN_TOLERANCE)

stats: ## Row counts per database and table
	$(ADVSIM) stats

demo: PROFILE = tiny
demo: deploy backfill validate stats ## Deploy, backfill the tiny profile, validate and show counts

# --- simulator container -----------------------------------------------------

sim-build: ## Build the advsim image
	docker compose build advsim

sim-up: ## Start the advsim container: backfills PROFILE if a database is empty, then streams at SPEED
	ADVSIM_ARGS="$(SERVE_ARGS)" docker compose up -d --build advsim
	@echo "advsim started; follow it with: make sim-logs"

sim-down: ## Stop and remove the advsim container (databases keep running)
	docker compose rm -sf advsim

sim-logs: ## Follow the advsim container output
	docker compose logs -f advsim

sim-shell: ## Shell in a one-off advsim container (advsim CLI on PATH)
	docker compose run --rm --entrypoint bash advsim

# --- lake + ETL ------------------------------------------------------------

lake-up: ## Start the lake: pg-lake, HDFS namenode/datanode, Hive metastore + HiveServer2
	$(LAKE) up -d --build --wait $(LAKE_SVCS)

lake-down: ## Stop the lake (volumes kept)
	$(LAKE) rm -sf $(LAKE_SVCS) advetl hue hue-db-init

lake-status: ## Health of the lake containers
	$(LAKE) ps $(LAKE_SVCS)

lake-destroy: lake-down ## DELETE the lake volumes (HDFS data, metastore, ETL state); sources untouched
	docker volume rm $$(docker volume ls -q --filter label=adv.lake=true \
		--filter label=com.docker.compose.project=$(notdir $(CURDIR))) 2>/dev/null || true

etl-build: ## Build the advetl image
	$(LAKE) build advetl

etl-check: ## Check sources (and model drift), control DB, HDFS and HiveServer2
	$(ADVETL) check $(DB_ARGS)

etl-init: ## Create the control schema, lake directories and Hive tables (idempotent)
	$(ADVETL) init $(DB_ARGS)

etl-extract: ## Extract changed rows into new Hive partitions (DB, TABLE, FULL=1, LOOKBACK, ETL_WORKERS)
	$(ADVETL) extract $(ETL_ARGS)

etl-plan: ## Show what etl-extract would do per table, without writing
	$(ADVETL) extract $(ETL_ARGS) --dry-run

etl-status: ## Recent runs and per-table load status
	$(ADVETL) status $(DB_ARGS) --tables

etl-reset: ## Forget watermarks (DB, TABLE) so the next extract is full
	$(ADVETL) reset-state $(DB_ARGS) $(foreach t,$(TABLE),--table $(t)) --yes

beeline: ## Hive shell, or one statement: make beeline Q='SHOW TABLES IN raw_crm_db'
	$(LAKE) exec hiveserver2 beeline -u 'jdbc:hive2://localhost:10000/' --silent=true $(if $(Q),-e "$(Q)")

hdfs-ls: ## List lake files: make hdfs-ls HDFS_PATH=/warehouse/raw/crm_db
	$(LAKE) exec namenode hdfs dfs -ls -R $(HDFS_PATH)

# --no-deps: `up hue` would also recreate the namenode, metastore and HiveServer2 it depends on
# (Compose 2.20), interrupting running queries and extracts. The lake must already be up.
hue-up: ## Start Hue on http://localhost:8888 (Hive editor + HDFS browser; login admin/admin); needs make lake-up
	@$(LAKE) ps --status running --services | grep -qx hiveserver2 || { echo "the lake is not running: make lake-up first" >&2; exit 2; }
	$(LAKE) build hue
	$(LAKE) run --rm --no-deps hue-db-init
	$(LAKE) up -d --no-deps --wait hue
	@echo "Hue: http://localhost:8888  user $${HUE_ADMIN_USER:-admin} / password $${HUE_ADMIN_PASSWORD:-admin}"

hue-down: ## Stop Hue (its saved queries stay in pg-lake)
	$(LAKE) rm -sf hue hue-db-init

hue-logs: ## Follow Hue's output
	$(LAKE) logs -f hue

# name|url|how to start it|note
UIS := "Hue: Hive editor, tables, files|http://localhost:8888|make hue-up|login $${HUE_ADMIN_USER:-admin} / $${HUE_ADMIN_PASSWORD:-admin}" \
	"HDFS namenode|http://localhost:9870|make lake-up|files: Utilities > Browse the file system" \
	"HDFS datanode|http://localhost:9864|make lake-up|" \
	"HiveServer2|http://localhost:10002|make lake-up|sessions and queries"

ui: ## Web UIs: URL and whether each one is up right now
	@printf "%-32s %-24s %s\n" "UI" "URL" "STATUS"
	@for row in $(UIS); do \
		IFS='|' read -r name url start note <<< "$$row"; \
		code=$$(curl -s -o /dev/null -m 3 -w '%{http_code}' "$$url"); \
		if [ "$$code" != "000" ]; then status="up$${note:+  ($$note)}"; else status="down  (start: $$start)"; fi; \
		printf "%-32s %-24s %s\n" "$$name" "$$url" "$$status"; \
	done

# --- end to end ------------------------------------------------------------

pipeline: sim-down ## Start everything, simulate (backfill if empty + DURATION live), extract every table
	@echo "== 1/4 services: six sources + lake"
	docker compose up -d --wait
	$(LAKE) up -d --build --wait $(LAKE_SVCS)
	@echo "== 2/4 source databases: deployed only when missing (existing data is kept)"
	@missing=""; \
	$(foreach db,$(DBS),docker compose exec -T $(SVC_$(db)) psql -U postgres -Atqc \
		"SELECT 1 FROM pg_database WHERE datname = '$(db)'" | grep -q 1 || missing="$$missing $(db)";) \
	if [ -n "$$missing" ]; then \
		echo "missing:$$missing -> deploying the six databases"; scripts/verify.sh --keep; \
	else echo "all six databases exist"; fi
	@echo "== 3/4 simulation: backfill $(PROFILE) if a database is empty, then $(or $(DURATION),$(PIPELINE_DURATION)) live at x$(SPEED)"
	$(SIM_RUN) serve $(SERVE_ARGS) --duration $(or $(DURATION),$(PIPELINE_DURATION))
	@echo "== 4/4 ETL: every source table into the lake"
	$(ETL_RUN) init
	$(ETL_RUN) extract $(if $(filter 1,$(FULL)),--full) $(call opt,--lookback,$(LOOKBACK)) $(call opt,--workers,$(ETL_WORKERS))
	$(ETL_RUN) status

# --- housekeeping ----------------------------------------------------------

clean: ## Remove Python, pytest and ruff caches
	rm -rf .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -not -path './.venv/*' -prune -exec rm -rf {} +
