# Architecture

```mermaid
flowchart LR
  st[IoT stations] -- "MQTTS :8883<br/>login per station" --> mq[mosquitto]
  mq -- "+/+/measurements" --> ing[ingestion]
  ing --> db[(TimescaleDB<br/>db platform<br/>schema per project)]
  mig[migrate<br/>at start] -. "projects/*/project.yaml" .-> db
  user[Browser / developers] -- "HTTPS :443" --> cad[caddy]
  cad --> gf[grafana] & mlf[mlflow]
  gf --> db
  mlf --> mdb[(Postgres<br/>db mlflow)]
  mlf --> art[(artifacts volume)]
  dev[Developer PC<br/>local training] -- "promoted models" --> cad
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
| `grafana` | `grafana/grafana:12.4.0` | Dashboards, one folder per project from `projects/<id>/*.json` |
| `backup` | same image as `db` | Daily `pg_dumpall` and artifact archive to `BACKUP_DIR` |

The platform image (`Dockerfile`, `ghcr.io/multirh/mrh-services`) holds the Python package in `src/mrh_services`.
Coming next: the forecaster of each project (in the project's own image) and the forecast API.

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
  `grafana_ro` (read), `mlflow`.
- MQTT: one login per station; the ACL lets a station publish only to its own topic.
- All images are pinned; updates are reviewed changes.

## Memory (6 GB VPS)

Each container has a memory limit, so a leak takes down only that service, and the database is the last one the
kernel's OOM killer picks.

| Service | Limit | Service | Limit |
| --- | --- | --- | --- |
| `db` | 2 GB (`shared_buffers` 512 MB) | `grafana` | 384 MB |
| `mlflow` | 768 MB (2 workers) | `backup` | 256 MB |
| `caddy` | 128 MB | `ingestion`, `migrate` | 128 MB each |
| `mosquitto` | 64 MB | forecasters (next PR) | about 1 GB |
