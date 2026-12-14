# Architecture

```mermaid
flowchart LR
  st[IoT stations] -- "MQTTS :8883<br/>login per station" --> mq[mosquitto]
  mq -- "+/+/measurements" --> ing[ingestion]
  ing --> db[(TimescaleDB<br/>db platform<br/>schema per project)]
  mig[migrate<br/>at start] -. "projects/*/project.yaml" .-> db
  user[Browser / developers] -- "HTTPS :443" --> cad[caddy]
  cad --> gf[grafana] & mlf[mlflow] & api[api]
  api -- "read forecasts" --> db
  client[API clients<br/>X-API-Key] -- "HTTPS :443" --> cad
  gf --> db
  mlf --> mdb[(Postgres<br/>db mlflow)]
  mlf --> art[(artifacts volume)]
  dev[Developer PC<br/>local training] -- "promoted models" --> cad
  sch[scheduler] -- "last window" --> db
  sch -- "POST /forecast" --> fc[forecaster-&lt;id&gt;<br/>project image]
  fc -- "models:/…@champion" --> mlf
  sch -- "forecasts" --> db
  bk[backup] -.-> db & mdb & art
```

## Services

| Service | Image | Role |
| --- | --- | --- |
| `caddy` | `caddy:2.11-alpine` | Reverse proxy, automatic HTTPS (Let's Encrypt; local CA with `compose.local.yaml`), MLflow logins, certificate for MQTTS |
| `db` | `timescale/timescaledb:2.25.0-pg17` | One Postgres: database `mlflow` (MLflow backend) and database `platform` (one schema per project) |
| `migrate` | platform image | Runs at every start: creates or updates each project's schema from its manifest, then exits |
| `ingestion` | platform image | Subscribes to `+/+/measurements`, validates each message against its project's manifest, writes `<project>.measurements` |
| `mosquitto` | `eclipse-mosquitto:2.0.23` | MQTT broker: MQTTS on 8883 (public), 1883 internal only, no anonymous access |
| `mlflow` | `mlflow/Dockerfile` (MLflow 3.18 + psycopg) | Tracking server and model registry; artifacts in the `mlflow_artifacts` volume, served through the server |
| `scheduler` | platform image | Every `interval_minutes` per project: reads the last window per station, calls the project's forecaster, writes `<project>.forecasts` |
| `forecaster-<id>` | the project's image, or the generic forecaster image | Serves the station models at the alias `champion` over HTTP (internal only); generated from the manifests into `compose.projects.yaml` |
| `api` | platform image | Forecast API at `api.<DOMAIN>` (FastAPI): API keys, rate limits, reads forecasts with the role `api` ([Forecast API](api.md)) |
| `grafana` | `grafana/grafana:12.4.0` | Dashboards, one folder per project from `projects/<id>/*.json` |
| `backup` | same image as `db` | Daily `pg_dumpall` and artifact archive to `BACKUP_DIR` |

Both platform images come from `Dockerfile`: `ghcr.io/multirh/mrh-services` (target `platform`) and
`ghcr.io/multirh/mrh-services-forecaster` (target `forecaster`, with MLflow).

## Projects

A project joins with one folder, `projects/<id>/`: `project.yaml` and optionally Grafana dashboards. No platform
code changes. See [Projects](projects.md).

| From the manifest | Becomes |
| --- | --- |
| `id` | database schema `<id>`, MQTT topics `<id>/<station>/measurements`, Grafana folder |
| `timestamp` | the payload key holding the time of a reading (RFC 3339 with a time zone) |
| `measurements` | payload key → column of `<id>.measurements` (double precision) |
| `compress_after_days`, `retention_days` | TimescaleDB compression and retention policies |

`<id>.measurements(time, station, <columns>)` is a hypertable (7-day chunks) with primary key `(station, time)`,
so a redelivered message is stored once.

## Data flow and validation

1. A station publishes to `<project>/<station>/measurements` over MQTTS, logged in as `<project>.<station>`.
   The ACL allows only that topic.
2. `ingestion` receives it (QoS 1, persistent session: the broker keeps messages while ingestion is down) and
   rejects, with a log line, anything invalid: unknown project, bad station ID, not JSON, more than 16 KB,
   missing or zone-less timestamp, a time more than 5 minutes in the future, non-numeric values, no known
   measurement. Unknown payload keys are ignored.
3. While the database is unreachable, ingestion retries the current message with backoff (up to 30 s) instead of
   dropping it.

## Forecasting

```mermaid
sequenceDiagram
  participant S as scheduler
  participant DB as TimescaleDB
  participant F as forecaster-<id>
  participant M as MLflow
  S->>F: GET /model-info (version, forecaster_spec)
  F->>M: version of <model>@champion (at most every 60 s)
  M-->>F: version (load it if it changed)
  F-->>S: window, horizon, step, inputs
  S->>DB: last complete window (valid_measurements, averaged per step)
  S->>F: POST /forecast {station, target, horizon, times, inputs}
  F-->>S: {model, version, values}
  S->>DB: INSERT <id>.forecasts
```

- The forecaster runs in **the project's image**, which holds the code and dependencies but never the model. A
  project with extra packages builds it `FROM ghcr.io/multirh/mrh-services-forecaster` and adds them; a project
  without extra packages uses the generic image. This keeps one project's ML libraries out of the platform.
- The model's window settings (features, input and output length, step) are in its MLflow metadata
  `forecaster_spec`, so a promoted model may change them. The model receives either aq_forecasting's request
  records (`model_input: records`) or a DataFrame (`frame`); scaler and feature engineering are in its pyfunc.
- Readings are stored raw; ranges from the manifest are applied on read in `<id>.valid_measurements`.
- Stations without a full window, or with gaps, are skipped; a failing station or target does not stop the others.
- `<id>.models`: each version served per station and target, with its shared MLflow tags (promotion record,
  origin) and when it was first and last seen.
- `<id>.forecasts(issued_at, station, target, horizon, window_end, horizon_ts, value, model_name,
  model_version)`: every forecast says
  which model version made it.

## Models

Models are developed and trained locally (local MLflow for experiments). Only versions meant to be served are
logged to the platform MLflow (`https://mlflow.<DOMAIN>`, one login per developer), as a pyfunc with everything
needed to forecast. Aliases mark them: `challenger` (new candidate) and `champion` (served). Promotion moves
`champion` and needs no redeploy; rolling back points it at the previous version.

## Security

- Public ports: 80 and 443 (Caddy) and 8883 (MQTTS). Postgres, MLflow, Grafana and plain MQTT are only on the
  internal Docker network.
- Secrets live in `.env` and `secrets/` (never committed); `scripts/init-env.sh` generates them.
- Database roles per client: `platform_admin` (owns the project schemas, used by `migrate`), `ingest` (insert),
  `forecaster` (reads valid measurements, writes forecasts), `api` (reads forecasts and key hashes),
  `grafana_ro` (read), `mlflow`.
- API: keys stored as SHA-256 hashes, scoped per project, rate-limited per key; error details stay in the log.
- MQTT: one login per station; the ACL lets a station publish only to its own topic.
- All images are pinned; updates are reviewed changes.

## Memory (6 GB VPS)

Each container has a memory limit, so a leak takes down only that service, and the database is the last one the
kernel's OOM killer picks.

| Service | Limit | Service | Limit |
| --- | --- | --- | --- |
| `db` | 2 GB (`shared_buffers` 512 MB) | `grafana` | 384 MB |
| `mlflow` | 1 GB (1 worker) | `backup` | 256 MB |
| `caddy` | 128 MB | `ingestion`, `migrate` | 128 MB each |
| `mosquitto` | 64 MB | `api` | 192 MB |
| `scheduler` | 128 MB | each forecaster | `memory_mb` (default 1 GB) |
