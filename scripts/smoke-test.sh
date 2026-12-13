#!/usr/bin/env bash
# End-to-end check of a running stack (local or cloud), from the repo folder:
#   docker compose up -d --build --wait && scripts/smoke-test.sh
# MQTTS -> ingestion -> TimescaleDB for project "aq", the MQTT ACL, invalid payloads, MLflow auth + run +
# registry + alias through Caddy, and Grafana with its data source. Test data is removed at the end.
# With the CI-only project projects/smoke (see tests/smoke/project.yaml) it also tests forecasting:
# measurements -> scheduler -> generic forecaster -> MLflow model at @champion -> smoke.forecasts.
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
set -a
# shellcheck source=/dev/null
source .env
set +a

project=aq
station=SMOKE$RANDOM
password=$(openssl rand -hex 12)
model=smoke-test-model
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok   $*"; }
psql_platform() { docker compose exec -T db psql -U postgres -d platform -tAc "$1"; }

cleanup() {
    psql_platform "DELETE FROM $project.measurements WHERE station LIKE 'SMOKE%'" >/dev/null || true
    scripts/remove-station.sh "$project" "$station" >/dev/null 2>&1 || true
    if [[ -f projects/smoke/project.yaml ]]; then
        psql_platform "DELETE FROM smoke.measurements; DELETE FROM smoke.forecasts" >/dev/null || true
        scripts/remove-station.sh smoke "$station" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

# TLS trust: Caddy's local CA on a local VM, the system CAs (Let's Encrypt) in the cloud.
curl_tls=()
mqtt_ca=/etc/ssl/certs/ca-certificates.crt
if [[ ${CERT_ISSUER:-} == local ]]; then
    docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt ./local-ca.crt >/dev/null
    chmod 644 ./local-ca.crt   # a public CA certificate; containers read it as another user
    curl_tls=(--cacert ./local-ca.crt)
    mqtt_ca=/caddy/caddy/pki/authorities/local/root.crt
fi
https() { # https SUBDOMAIN PATH [curl args...]: status code through Caddy on this host
    local host="$1.$DOMAIN" path=$2; shift 2
    curl -s -o /dev/null -w '%{http_code}' "${curl_tls[@]}" \
        --resolve "$host:443:127.0.0.1" "$@" "https://$host$path"
}
rows() { psql_platform "SELECT count(*) FROM $project.measurements WHERE $1"; }
wait_rows() { # wait_rows WHERE EXPECTED: up to 30 s
    for _ in $(seq 1 15); do
        [[ $(rows "$1") == "$2" ]] && return 0
        sleep 2
    done
    return 1
}

# 1. MQTTS publish -> ingestion -> aq.measurements
scripts/add-station.sh "$project" "$station" "$password" >/dev/null
sleep 1
pub() { # pub TOPIC PAYLOAD (TLS on 8883; --insecure skips only the host name check)
    docker compose exec -T mosquitto mosquitto_pub -h 127.0.0.1 -p 8883 --cafile "$mqtt_ca" \
        --insecure -u "$project.$station" -P "$password" -q 1 -t "$1" -m "$2"
}
now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
earlier=$(date -u -d '-1 minute' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v-1M +%Y-%m-%dT%H:%M:%SZ)
pub "$project/$station/measurements" "{\"ts\": \"$earlier\", \"CO2\": \"not a number\"}"   # rejected
pub "$project/${station}X/measurements" "{\"ts\": \"$now\", \"CO2\": 999}" || true         # refused by the ACL
pub "$project/$station/measurements" "{\"ts\": \"$now\", \"TEM\": 21.5, \"HUM\": 40, \"VOC\": 100, \"CO2\": 612}"
wait_rows "station = '$station' AND co2 = 612" 1 || fail "measurement not in $project.measurements after 30 s"
ok "MQTTS measurement stored in $project.measurements by the ingestion service"
[[ $(rows "station = '$station' AND time = '$earlier'") == 0 ]] || fail "invalid payload was stored"
ok "invalid payload rejected, ingestion kept running"
[[ $(rows "station = '${station}X'") == 0 ]] || fail "ACL let a station write another station's topic"
ok "MQTT ACL blocks other stations' topics"

# 2. MLflow behind Caddy: auth, run, registry, alias
[[ $(https mlflow /health) == 401 ]] || fail "MLflow reachable without credentials"
[[ $(https mlflow /health -u "$MLFLOW_USER:$MLFLOW_PASSWORD") == 200 ]] || fail "MLflow login"
ok "MLflow requires a login"

ca_mount=()
[[ ${CERT_ISSUER:-} == local ]] && ca_mount=(-v "$PWD/local-ca.crt:/etc/mrh/ca.crt:ro" -e REQUESTS_CA_BUNDLE=/etc/mrh/ca.crt)
mlflow_python() { # mlflow_python [docker run args...] < script.py: Python in the MLflow image, through Caddy
    # -i matters: without it docker passes no stdin and python runs an empty script (and "succeeds").
    docker run --rm -i "${ca_mount[@]}" --add-host "mlflow.$DOMAIN:host-gateway" \
        -e MLFLOW_TRACKING_URI="https://mlflow.$DOMAIN" \
        -e MLFLOW_TRACKING_USERNAME="$MLFLOW_USER" -e MLFLOW_TRACKING_PASSWORD="$MLFLOW_PASSWORD" \
        "$@" mrh/mlflow:3.18.0 python -
}
mlflow_python -e MODEL="$model" <<'PY'
import os
import mlflow
from mlflow.tracking import MlflowClient

class Plus1(mlflow.pyfunc.PythonModel):
    def predict(self, context, model_input):
        return model_input + 1

name = os.environ["MODEL"]
mlflow.set_experiment("smoke-test")
with mlflow.start_run() as run:
    mlflow.log_metric("r2", 0.5)
    info = mlflow.pyfunc.log_model(name="model", python_model=Plus1(), registered_model_name=name)
client = MlflowClient()
version = info.registered_model_version
client.set_registered_model_alias(name, "champion", version)
loaded = mlflow.pyfunc.load_model(f"models:/{name}@champion")
assert list(loaded.predict([1, 2])) == [2, 3]
client.delete_registered_model(name)
client.delete_experiment(run.info.experiment_id)
print(f"registered {name} v{version}, alias champion, loaded and predicted")
PY
ok "MLflow run, artifact upload, registry and alias through Caddy"

# 3. Grafana, its TimescaleDB data source and the project dashboard
[[ $(https dashboard /api/health) == 200 ]] || fail "Grafana health"
grafana=(-u "$GRAFANA_ADMIN_USER:$GRAFANA_ADMIN_PASSWORD")
[[ $(https dashboard /api/datasources/uid/platform-timescaledb/health "${grafana[@]}") == 200 ]] \
    || fail "Grafana data source"
[[ $(https dashboard /api/dashboards/uid/aq-overview "${grafana[@]}") == 200 ]] || fail "aq dashboard missing"
ok "Grafana, the platform data source and the aq dashboard"

# 4. Forecasting (CI-only project "smoke", generic forecaster image)
if [[ -f projects/smoke/project.yaml ]]; then
    scripts/add-station.sh smoke "$station" "$password" >/dev/null
    sleep 1
    for minutes_ago in 3 2 1; do
        ts=$(date -u -d "-$minutes_ago minutes" +%Y-%m-%dT%H:%M:00Z)
        co2=$((400 + (3 - minutes_ago) * 10))   # 400, 410, 420
        docker compose exec -T mosquitto mosquitto_pub -h 127.0.0.1 -p 8883 --cafile "$mqtt_ca" --insecure \
            -u "smoke.$station" -P "$password" -q 1 -t "smoke/$station/measurements" \
            -m "{\"ts\": \"$ts\", \"CO2\": $co2, \"TEM\": 20}"
    done
    for _ in $(seq 1 15); do
        [[ $(psql_platform "SELECT count(*) FROM smoke.measurements WHERE station = '$station'") == 3 ]] && break
        sleep 2
    done
    [[ $(psql_platform "SELECT count(*) FROM smoke.measurements WHERE station = '$station'") == 3 ]] \
        || fail "smoke measurements not stored"

    # A model per station at @champion: returns last CO2 + 1, + 2, ... (model from code: no pickling).
    docker run --rm "${ca_mount[@]}" --add-host "mlflow.$DOMAIN:host-gateway" \
        -e MLFLOW_TRACKING_URI="https://mlflow.$DOMAIN" \
        -e MLFLOW_TRACKING_USERNAME="$MLFLOW_USER" -e MLFLOW_TRACKING_PASSWORD="$MLFLOW_PASSWORD" \
        -e MODEL="smoke-co2-$station" mrh/mlflow:3.18.0 sh -c 'cat > /tmp/model.py <<PY
import mlflow
from mlflow.models import set_model


class LastPlusStep(mlflow.pyfunc.PythonModel):
    def predict(self, context, model_input, params=None):
        last = float(model_input["co2"].iloc[-1])
        return [last + step for step in range(1, 5)]


set_model(LastPlusStep())
PY
python - <<PY
import os
import mlflow
from mlflow import MlflowClient

name = os.environ["MODEL"]
mlflow.set_experiment("smoke-test-forecast")
with mlflow.start_run():
    info = mlflow.pyfunc.log_model(name="model", python_model="/tmp/model.py", registered_model_name=name)
MlflowClient().set_registered_model_alias(name, "champion", info.registered_model_version)
print(f"registered {name} v{info.registered_model_version} at champion")
PY'
    docker compose exec -T scheduler mrh-services forecast-once smoke || fail "forecast-once smoke failed"
    values=$(psql_platform "SELECT string_agg(value::text, ',' ORDER BY horizon_ts) FROM smoke.forecasts
                            WHERE station = '$station' AND target = 'co2'")
    [[ $values == "421,422,423,424" ]] || fail "unexpected forecasts: '$values' (expected 421,422,423,424)"
    ok "scheduler -> forecaster -> MLflow @champion -> smoke.forecasts"

    docker run --rm "${ca_mount[@]}" --add-host "mlflow.$DOMAIN:host-gateway" \
        -e MLFLOW_TRACKING_URI="https://mlflow.$DOMAIN" \
        -e MLFLOW_TRACKING_USERNAME="$MLFLOW_USER" -e MLFLOW_TRACKING_PASSWORD="$MLFLOW_PASSWORD" \
        -e MODEL="smoke-co2-$station" mrh/mlflow:3.18.0 python -c "
import os
from mlflow import MlflowClient
client = MlflowClient()
client.delete_registered_model(os.environ['MODEL'])
client.delete_experiment(client.get_experiment_by_name('smoke-test-forecast').experiment_id)
" >/dev/null
fi

echo "smoke test passed"
