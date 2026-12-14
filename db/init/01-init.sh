#!/bin/sh
# First start only (empty data volume): roles and databases. Project schemas are created by the `migrate`
# service from projects/*/project.yaml, at every start. Passwords come from the environment (compose.yaml, .env).
set -e

psql -v ON_ERROR_STOP=1 --username postgres <<SQL
CREATE ROLE platform_admin LOGIN PASSWORD '${PLATFORM_ADMIN_DB_PASSWORD}';
CREATE ROLE mlflow LOGIN PASSWORD '${MLFLOW_DB_PASSWORD}';
CREATE ROLE ingest LOGIN PASSWORD '${INGEST_DB_PASSWORD}';
CREATE ROLE forecaster LOGIN PASSWORD '${FORECASTER_DB_PASSWORD}';
CREATE ROLE api LOGIN PASSWORD '${API_DB_PASSWORD}';
CREATE ROLE grafana_ro LOGIN PASSWORD '${GRAFANA_DB_PASSWORD}';
CREATE DATABASE mlflow OWNER mlflow;
CREATE DATABASE platform OWNER platform_admin;
REVOKE CONNECT ON DATABASE mlflow FROM PUBLIC;
SQL

# TimescaleDB needs a superuser to install; everything else is owned by platform_admin.
psql -v ON_ERROR_STOP=1 --username postgres --dbname platform -c "CREATE EXTENSION IF NOT EXISTS timescaledb;"
