#!/usr/bin/env bash
# Validate both compose files with dummy settings (no .env and no Docker daemon needed).
set -euo pipefail
cd "$(dirname "$0")/.."
export DOMAIN=example.org POSTGRES_PASSWORD=x PLATFORM_ADMIN_DB_PASSWORD=x MLFLOW_DB_PASSWORD=x \
    INGEST_DB_PASSWORD=x GRAFANA_DB_PASSWORD=x MQTT_INGEST_PASSWORD=x GRAFANA_ADMIN_PASSWORD=x
docker compose --env-file /dev/null -f compose.yaml config -q
docker compose --env-file /dev/null -f compose.yaml -f compose.local.yaml config -q
