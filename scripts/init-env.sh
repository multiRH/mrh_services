#!/usr/bin/env bash
# Create .env with random secrets and secrets/mlflow-users. Run once per VM; never commit either.
#   scripts/init-env.sh 203-0-113-5.sslip.io ops@example.org   # cloud VM, public IP 203.0.113.5
#   scripts/init-env.sh localhost                              # local VM (adds compose.local.yaml)
# COMPOSE_FILE always includes compose.projects.yaml (the generated per-project forecasters).
set -euo pipefail
export MSYS_NO_PATHCONV=1   # Git Bash on Windows: keep container paths as they are
cd "$(dirname "$0")/.."

domain=${1:?usage: init-env.sh DOMAIN [ACME_EMAIL]}
email=${2:-}
[[ -e .env ]] && { echo ".env exists; delete it first to regenerate" >&2; exit 1; }

secret() { openssl rand -hex 24; }
mlflow_password=$(secret)
mkdir -p secrets
chmod 700 secrets
hash=$(docker run --rm caddy:2.11-alpine caddy hash-password --plaintext "$mlflow_password")
echo "mlflow $hash" > secrets/mlflow-users
chmod 644 secrets/mlflow-users   # read by caddy inside its container; the hashes are not the passwords

{
    if [[ $domain == localhost ]]; then
        echo "COMPOSE_FILE=compose.yaml:compose.projects.yaml:compose.local.yaml"
        echo "CERT_ISSUER=local"
    else
        echo "COMPOSE_FILE=compose.yaml:compose.projects.yaml"
    fi
    echo "DOMAIN=$domain"
    echo "ACME_EMAIL=$email"
    echo "POSTGRES_PASSWORD=$(secret)"
    echo "PLATFORM_ADMIN_DB_PASSWORD=$(secret)"
    echo "MLFLOW_DB_PASSWORD=$(secret)"
    echo "INGEST_DB_PASSWORD=$(secret)"
    echo "GRAFANA_DB_PASSWORD=$(secret)"
    echo "FORECASTER_DB_PASSWORD=$(secret)"
    echo "API_DB_PASSWORD=$(secret)"
    echo "MQTT_INGEST_PASSWORD=$(secret)"
    echo "MLFLOW_USER=mlflow"
    echo "MLFLOW_PASSWORD=$mlflow_password"
    echo "GRAFANA_ADMIN_USER=admin"
    echo "GRAFANA_ADMIN_PASSWORD=$(secret)"
    echo "PLATFORM_TAG=local"
} > .env
chmod 600 .env
echo "wrote .env and secrets/mlflow-users for $domain (keep a copy of .env in your password manager)"
