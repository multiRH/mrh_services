# mrh_services

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![REUSE status](https://api.reuse.software/badge/github.com/multiRH/mrh_services)](https://api.reuse.software/info/github.com/multiRH/mrh_services)
[![Project status: WIP](https://www.repostatus.org/badges/latest/wip.svg)](https://www.repostatus.org/#wip)
[![CI](https://github.com/multiRH/mrh_services/actions/workflows/ci.yml/badge.svg)](https://github.com/multiRH/mrh_services/actions/workflows/ci.yml)
[![Docs](https://img.shields.io/badge/docs-GitHub%20Pages-blue)](https://multirh.github.io/mrh_services/)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit)](https://github.com/pre-commit/pre-commit)
[![Conventional Commits](https://img.shields.io/badge/Conventional%20Commits-1.0.0-%23FE5196?logo=conventionalcommits&logoColor=white)](https://conventionalcommits.org)
[![Citation](https://img.shields.io/badge/cite-CITATION.cff-blue.svg)](CITATION.cff)

The shared platform of the multiRH projects, on **one Linux VM** (local, or a cloud VPS with a public IP):

- **MQTTS** broker (Mosquitto, one login per station) and a **multi-project ingestion** service
- **TimescaleDB**, one schema per project
- **MLflow** tracking server and model registry for the models that are served
- **Forecasting**: a scheduler and one forecaster per project (the project's image) serving the `champion` models
- **Forecast API** (FastAPI) at `api.<DOMAIN>`: `/v1/{project}/forecast`, API keys and rate limits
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
5. **Forecasts in your program**: `curl -H "X-API-Key: <key>" https://api.<DOMAIN>/v1/aq/forecast` with a key
   from the administrator; all endpoints at `https://api.<DOMAIN>/docs`.

Privacy and cost: measurements stay on the platform's VM; nothing is sent to third parties. The platform makes no
paid API calls.

## Quick start (administrators)

```bash
scripts/init-env.sh localhost        # cloud: scripts/init-env.sh <ip-with-dashes>.sslip.io you@example.org
docker compose up -d --build --wait
scripts/smoke-test.sh
scripts/add-station.sh aq PGB        # a station login
docker compose run --rm migrate api-key create partner --project aq   # an API key (printed once)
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
uv run pre-commit install           # also the commit-msg hook: Conventional Commits
uv run pre-commit run --all-files    # the same checks as CI: hooks, REUSE, shellcheck, compose config, tests, docs
uv run python -m pytest
```

Contributing: [CONTRIBUTING.md](CONTRIBUTING.md). Citing: [CITATION.cff](CITATION.cff).

## License

[MIT](LICENSE), © 2026 multiRH project. Licensing of every file: [REUSE.toml](REUSE.toml).
