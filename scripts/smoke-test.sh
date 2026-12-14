#!/usr/bin/env bash
# End-to-end check of a running stack (local or cloud), from the repo folder:
#   docker compose up -d --build --wait && scripts/smoke-test.sh
# MQTTS -> ingestion -> TimescaleDB for project "aq", the MQTT ACL, invalid payloads, MLflow auth + run +
# registry + alias through Caddy, Grafana with its data source, and the forecast API (keys, scopes). Test data and
# keys are removed at the end.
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
    psql_platform "DELETE FROM platform.api_keys WHERE name LIKE 'smoke-test-%'" >/dev/null || true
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
https_body() { # https_body SUBDOMAIN PATH [curl args...]: response body through Caddy
    local host="$1.$DOMAIN" path=$2; shift 2
    curl -s "${curl_tls[@]}" --resolve "$host:443:127.0.0.1" "$@" "https://$host$path"
}
api_key() { # api_key NAME [--project P]: create a key, print it
    docker compose run --rm -T migrate api-key create "smoke-test-$1" "${@:2}" 2>/dev/null | tail -1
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
        return [value + 1 for value in model_input]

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

# 4. Forecast API behind Caddy: keys, project scope (forecasts themselves are checked in 5)
[[ $(https api /health) == 200 ]] || fail "API health"
[[ $(https api /v1/projects) == 401 ]] || fail "API answered without a key"
[[ $(https api /v1/projects -H "X-API-Key: mrh_wrong") == 401 ]] || fail "API accepted a wrong key"
aq_key=$(api_key "aq-$RANDOM" --project aq)
[[ $aq_key == mrh_* ]] || fail "api-key create printed '$aq_key'"
[[ $(https_body api /v1/projects -H "X-API-Key: $aq_key") == *'"id":"aq"'* ]] || fail "API projects with a key"
[[ $(https api /v1/aq/stations -H "X-API-Key: $aq_key") == 200 ]] || fail "API stations"
[[ $(https api /v1/aq/forecast -H "X-API-Key: $aq_key") == 404 ]] || fail "aq has no forecaster yet: expected 404"
if [[ -f projects/smoke/project.yaml ]]; then
    [[ $(https api /v1/smoke/forecast -H "X-API-Key: $aq_key") == 403 ]] || fail "aq key read project smoke"
fi
ok "forecast API: health, 401 without or with a wrong key, project scope of keys"

# 5. Forecasting (CI-only project "smoke", generic forecaster image), served like aq_forecasting models:
#    records in and out, window settings from the model's metadata "forecaster_spec" (3 steps of 1 minute, 4 out).
if [[ -f projects/smoke/project.yaml ]]; then
    scripts/add-station.sh smoke "$station" "$password" >/dev/null

    # A model per station at @champion: returns last CO2 + 1 ... + 4 (model from code: no pickling).
    model_dir=$(mktemp -d)
    cat > "$model_dir/model.py" <<'PY'
import mlflow
from mlflow.models import set_model


class LastPlusStep(mlflow.pyfunc.PythonModel):
    def predict(self, context, model_input, params=None):
        out = []
        for request in model_input:
            last = request["measurements"][-1]["CO2"]
            out.append({"station": request["station"], "co2_ppm": [last + step for step in range(1, 5)]})
        return out


set_model(LastPlusStep())
PY
    chmod 755 "$model_dir" && chmod 644 "$model_dir/model.py"
    mlflow_python -v "$model_dir:/models:ro" -e MODEL="smoke-co2-$station" <<'PY'
import os
import mlflow
from mlflow import MlflowClient

name = os.environ["MODEL"]
spec = {"features": ["CO2", "TEM"], "target": "CO2", "input_sequence_length": 3, "output_sequence_length": 4,
        "freq": "1min"}
mlflow.set_experiment("smoke-test-forecast")
with mlflow.start_run():
    info = mlflow.pyfunc.log_model(name="model", python_model="/models/model.py", registered_model_name=name,
                                   metadata={"forecaster_spec": spec})
client = MlflowClient()
version = info.registered_model_version
# Tags like aq_forecasting's promote/publish steps; only shared ones reach the platform (not data_path).
for tag, value in {"promotion_mae_ppm": "1.5", "source_model_version": "7", "data_path": "/home/x/data.parquet"}.items():
    client.set_model_version_tag(name, version, tag, value)
client.set_registered_model_alias(name, "champion", version)
print(f"registered {name} v{version} at champion")
PY

    # Readings for the minutes base-3 .. base (CO2 400, 410, 420, 430), plus an out-of-range CO2 (-5) and a
    # null TEM: both are stored raw and read as NULL in smoke.valid_measurements, so the averages ignore them.
    base=$(( $(date -u +%s) / 60 * 60 ))
    publish() { # publish SECONDS_FROM_BASE JSON_FIELDS
        local ts
        ts=$(date -u -d "@$((base + $1))" +%Y-%m-%dT%H:%M:%SZ)
        docker compose exec -T mosquitto mosquitto_pub -h 127.0.0.1 -p 8883 --cafile "$mqtt_ca" --insecure \
            -u "smoke.$station" -P "$password" -q 1 -t "smoke/$station/measurements" -m "{\"ts\": \"$ts\", $2}"
    }
    for minute in 0 1 2 3; do
        publish $(( (minute - 3) * 60 )) "\"CO2\": $((400 + minute * 10)), \"TEM\": 20"
    done
    publish -90 '"CO2": -5, "TEM": null'
    for _ in $(seq 1 15); do
        [[ $(psql_platform "SELECT count(*) FROM smoke.measurements WHERE station = '$station'") == 5 ]] && break
        sleep 2
    done
    [[ $(psql_platform "SELECT count(*) FROM smoke.measurements WHERE station = '$station'") == 5 ]] \
        || fail "smoke measurements not stored"
    [[ $(psql_platform "SELECT count(*) FROM smoke.valid_measurements
                        WHERE station = '$station' AND co2 IS NULL AND tem IS NULL") == 1 ]] \
        || fail "out-of-range value not NULL in smoke.valid_measurements"
    ok "raw readings stored; out-of-range and null values are NULL in smoke.valid_measurements"

    docker compose exec -T scheduler mrh-services forecast-once smoke || fail "forecast-once smoke failed"
    # The window ends with the last complete minute: base-1 (CO2 420), or base if the minute has turned since.
    values=$(psql_platform "SELECT string_agg(value::text || '@' || horizon, ',' ORDER BY horizon)
                            FROM smoke.forecasts WHERE station = '$station' AND target = 'co2'
                            AND horizon_ts = window_end + horizon * INTERVAL '1 minute'")
    [[ $values == "421@1,422@2,423@3,424@4" || $values == "431@1,432@2,433@3,434@4" ]] \
        || fail "unexpected forecasts: '$values' (expected 421..424 or 431..434 at horizons 1..4)"
    ok "scheduler -> forecaster (records, forecaster_spec) -> MLflow @champion -> smoke.forecasts"

    smoke_key=$(api_key "smoke-$RANDOM" --project smoke)
    body=$(https_body api "/v1/smoke/forecast?station=$station" -H "X-API-Key: $smoke_key")
    api_values=$(python3 -c '
import json, sys
[forecast] = json.loads(sys.argv[1])["forecasts"]
print(",".join("%g@%d" % (step["value"], step["horizon"]) for step in forecast["steps"]))' "$body") \
        || fail "API forecast: $body"
    [[ $api_values == "$values" ]] || fail "API forecast '$api_values' differs from the database '$values'"
    [[ $body == *'"unit":"ppm"'* && $body == *"\"model\":\"smoke-co2-$station\""* ]] \
        || fail "API forecast without unit or model: $body"
    ok "forecast API: /v1/smoke/forecast returns the stored forecast with unit and model"
    models=$(https_body api /v1/smoke/models -H "X-API-Key: $smoke_key")
    [[ $models == *'"promotion_mae_ppm":"1.5"'* && $models == *'"source_model_version":"7"'* ]] \
        || fail "API models without the promotion tags: $models"
    [[ $models != *data_path* ]] || fail "API models leaked a non-shared tag: $models"
    ok "forecast API: /v1/smoke/models shows the served version with its promotion tags"

    mlflow_python -e MODEL="smoke-co2-$station" >/dev/null <<'PY'
import os
from mlflow import MlflowClient

client = MlflowClient()
client.delete_registered_model(os.environ["MODEL"])
client.delete_experiment(client.get_experiment_by_name("smoke-test-forecast").experiment_id)
PY
    rm -rf "$model_dir"
fi

echo "smoke test passed"
