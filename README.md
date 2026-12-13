# mrh_services

[![CI](https://github.com/multiRH/mrh_services/actions/workflows/ci.yml/badge.svg)](https://github.com/multiRH/mrh_services/actions/workflows/ci.yml)
[![Docs](https://img.shields.io/badge/docs-GitHub%20Pages-blue)](https://multirh.github.io/mrh_services/)

The shared platform of the multiRH projects, on **one Linux VM** (local, or a cloud VPS with a public IP):

- **MQTTS** broker (Mosquitto, one login per station) and a **multi-project ingestion** service
- **TimescaleDB**, one schema per project
- **MLflow** tracking server and model registry for the models that are served
- **Forecasting**: a scheduler and one forecaster per project (the project's image) serving the `champion` models
- **Grafana** dashboards, one folder per project
- **Caddy** reverse proxy with automatic HTTPS, daily **backups**

Projects (starting with `aq_forecasting`) join with one folder in `projects/`, without platform code changes.

## For non-developers (short version)

Your administrator gives you the platform address `<DOMAIN>` and your login. Details:
[user guide](https://multirh.github.io/mrh_services/user-guide/).

1. **Dashboard**: open `https://dashboard.<DOMAIN>`, then *Dashboards → aq → Air quality: stations*.
2. **Connect a station**: host `mqtt.<DOMAIN>`, port `8883`, TLS on, user `aq.<station>` with the password from
   the administrator, topic `aq/<station>/measurements`, message
   `{"ts": "2026-12-08T12:00:00Z", "TEM": 21.4, "HUM": 41.0, "VOC": 102, "CO2": 612}`.
3. **Stale station** on the dashboard: nothing arrived for 30 minutes; check its power and network.
4. **Models**: `https://mlflow.<DOMAIN>`; the version with the alias **champion** makes the forecasts.

Privacy and cost: measurements stay on the platform's VM; nothing is sent to third parties. The platform makes no
paid API calls.

## Quick start (administrators)

```bash
scripts/init-env.sh localhost        # cloud: scripts/init-env.sh <ip-with-dashes>.sslip.io you@example.org
docker compose up -d --build --wait
scripts/smoke-test.sh
scripts/add-station.sh aq PGB        # a station login
```

Full guide: [documentation](https://multirh.github.io/mrh_services/) (VM set-up, architecture, projects,
operations, deployment set-up).

## Layout

```text
compose.yaml, compose.local.yaml   the stack; local override with Caddy's local CA
compose.projects.yaml              generated: one forecaster per project (mrh-services render-compose)
Dockerfile, src/mrh_services/      platform and forecaster images: manifests, migrations, ingestion, forecasting
projects/<id>/                     one folder per project: project.yaml + Grafana dashboards
caddy/ mlflow/ db/init/ mosquitto/ grafana/   service configuration
scripts/                           init-env, bootstrap-vm, add-station, add-mlflow-user, smoke-test, backup
tests/                             pytest (no network, no Docker)
docs/, mkdocs.yml                  documentation (GitHub Pages, Read the Docs layout)
```

## Development

```bash
uv sync
uv run pre-commit install
uv run pre-commit run --all-files    # the same checks as CI: hooks, shellcheck, compose config, tests, docs
uv run python -m pytest
```

## License

[MIT](LICENSE), © 2026 multiRH project.
