#!/bin/sh
# First start of pg-lake: the Hive metastore's backing database and the ETL control database.
set -e
psql -v ON_ERROR_STOP=1 -U postgres <<SQL
CREATE ROLE hive LOGIN PASSWORD '${HIVE_DB_PASSWORD:-hive}';
CREATE DATABASE metastore OWNER hive;
CREATE DATABASE etl_control;
SQL
