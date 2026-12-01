#!/bin/sh
# Idempotent: role and database `hue` in pg-lake for Hue's own metadata. Runs before Hue starts
# (compose service hue-db-init), so it also works on a pg-lake volume created before Hue existed.
set -e
psql -v ON_ERROR_STOP=1 -h pg-lake -U postgres -d postgres <<SQL
SELECT 'CREATE ROLE hue LOGIN PASSWORD ' || quote_literal('${HUE_DB_PASSWORD:-hue}')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'hue')\gexec
SELECT 'CREATE DATABASE hue OWNER hue'
 WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'hue')\gexec
SQL
echo "hue database ready"
