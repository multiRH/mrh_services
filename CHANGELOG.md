# Changelog

All notable changes are documented here, in the [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format,
one section per pull request, newest first.

## [Unreleased]

### Forecast API with API keys and rate limits (PR #5, not merged yet)

#### Added
- `api` service (FastAPI, platform image) at `https://api.<DOMAIN>`: `GET /v1/projects`, `/v1/{project}/stations`
  and `/v1/{project}/forecast` (latest forecast per station with steps, unit, model and version); OpenAPI at
  `/docs`.
- API keys in `platform.api_keys` (SHA-256 hashes, optional project scope), managed with
  `mrh-services api-key create | list | revoke`; database role `api` (read-only).
- Rate limit per key (`API_RATE_LIMIT_PER_MINUTE`, default 60; `429` with `Retry-After`) and per client IP for
  failed key checks.
- `GET /v1/{project}/models` and the table `<project>.models`: the version serving each station with its promotion
  record and origin (shared MLflow tags from aq_forecasting's `publish` / `promote` steps), and the history of
  versions served.
- `aq` dashboard: the persistence baseline next to the model in "accuracy per horizon", and the promotion record
  in "Model in use".
- Smoke test of the API through Caddy: 401 without or with a wrong key, project scope, the stored forecast and
  the model's promotion tags.
- Docs page "Forecast API"; user guide and README section on getting forecasts; the publish → promote workflow of
  aq_forecasting as the way to put a model on the platform.

#### Fixed
- Generic forecaster: read the request body before answering, so an unknown path no longer resets the connection
  (a flaky test on Windows).

**LLM usage:** none (no application LLM calls). Coding-assistant tokens (Claude Code) are not included.

### REUSE, citation and Conventional Commits ([PR #4](https://github.com/multiRH/mrh_services/pull/4), merged 2026-12-14)

#### Added
- `REUSE.toml` and `LICENSES/MIT.txt`: the repository is REUSE 3.3 compliant; the hook `reuse-lint-file` keeps it so.
- `CITATION.cff` (validated with cffconvert).
- Conventional Commits, enforced by a commit-msg hook (`conventional-pre-commit`); `CONTRIBUTING.md`.

**LLM usage:** none (no application LLM calls). Coding-assistant tokens (Claude Code) are not included.

### Forecasting: scheduler, generic forecaster and per-project services ([PR #3](https://github.com/multiRH/mrh_services/pull/3), merged 2026-12-13)

#### Added
- Manifest section `forecaster` (image and tag, model name template, alias, targets, inputs, frequency, window,
  horizon, interval, memory) and the table `<project>.forecasts` with the role `forecaster`.
- Generic forecaster image (`Dockerfile` target `forecaster`): serves any MLflow pyfunc per station at the alias
  `champion`, follows promotions without a redeploy; project images build `FROM` it.
- Scheduler service: every `interval_minutes`, reads the last window per station, calls the project's forecaster
  and writes the forecasts; `mrh-services forecast-once <project>` for one round now.
- `compose.projects.yaml` generated from the manifests (`mrh-services render-compose`), checked in pre-commit.
- Smoke test of the whole forecasting chain in CI (CI-only project `tests/smoke/project.yaml`), served like the
  aq_forecasting models.
- Aligned with the aq_forecasting data contract: measurements with unit and valid range in the manifest, the view
  `<project>.valid_measurements` (ranges checked on read, readings stored raw), model I/O as `records`
  (`ForecastRequest` / `ForecastResponse`) or `frame`, window settings read from the model's `forecaster_spec`
  metadata, and `horizon` / `window_end` in `<project>.forecasts`.
- `aq` dashboard: forecast vs measured in 15-minute steps with a 1000 ppm line, accuracy per horizon, model in
  use and delayed forecasts; measurement panels show valid readings only.
- README badges.

#### Fixed
- Smoke test: the MLflow check ran an empty script (`docker run` without `-i`) and always passed; it now runs,
  with a readable CA file and a check model that handles list input.

**LLM usage:** none (no application LLM calls). Coding-assistant tokens (Claude Code) are not included.

### Platform stack with multi-project ingestion ([PR #2](https://github.com/multiRH/mrh_services/pull/2), merged 2026-12-13)

#### Added
- Docker Compose stack for one VM (local or cloud): Caddy (HTTPS, hosts `dashboard.`, `mlflow.`, `mqtt.`),
  TimescaleDB (databases `platform` and `mlflow`), MLflow 3.18 with registry (artifacts on a volume, one login per
  developer), Mosquitto (MQTTS, per-station logins `<project>.<station>` and ACLs), Grafana, daily backups.
  Memory limits sized for a 6 GB VPS.
- Project manifests (`projects/<id>/project.yaml`) and the platform image (`Dockerfile`) with
  `mrh-services check | migrate | ingest`: `migrate` creates each project's schema at start, `ingestion`
  validates and stores MQTT measurements. First project: `aq` with its Grafana dashboard.
- Scripts: `init-env.sh`, `bootstrap-vm.sh` (KVM check, swap, chrony, security updates), `add-station.sh`,
  `remove-station.sh`, `add-mlflow-user.sh`, `smoke-test.sh`, `check-compose.sh`, `backup.sh`,
  `reload-mqtt-cert.sh`.
- CI job `smoke` (whole stack, end to end); pre-commit hooks shellcheck, compose config, project manifests.
- Docs: user guide, architecture, projects, VM set-up, operations; README.

#### Changed
- Model decision: promoted models go to the platform MLflow; the forecaster runs in the project's image and
  follows the `champion` alias (replaces "model baked into the image").

#### Removed
- Unused scaffold dependencies (streamlit, pandas, matplotlib, plotly, reportlab, pypdf, python-docx, requests,
  dotenv) and the Streamlit skill links that pointed into them.

**LLM usage:** none (no application LLM calls). Coding-assistant tokens (Claude Code) are not included.

### Add CLAUDE.md, deployment design, set-up guide and CI checks ([PR #1](https://github.com/multiRH/mrh_services/pull/1), merged 2026-12-13)

#### Added
- `CLAUDE.md`: platform goal, reusable patterns from the `environment_infra` reference, constraints from the task
  brief, model serving (model baked into a private per-project image) and CI/CD (GitHub Actions deploying over
  Tailscale + SSH to the local VM and the cloud VPS).
- `docs/deployment-setup.md`: one-time manual set-up of Tailscale, the machines, deploy keys and GitHub.
- `tailscale/policy.hujson`: Tailscale access policy (CI reaches the machines on SSH only), with tests.
- CI (`.github/workflows/ci.yml`) with the required checks `lint` (pre-commit: file hygiene, ruff, yamllint,
  `uv.lock`), `test (ubuntu-latest)`, `test (windows-latest)` (pytest with coverage) and `docs`
  (`mkdocs build --strict`).
- Docs site: MkDocs `readthedocs` theme with mkdocstrings, published by `.github/workflows/pages.yml`.
- Dev tooling: `dev` and `docs` dependency groups, ruff and pytest config, `.pre-commit-config.yaml`, LF line
  endings (`.gitattributes`), MIT `LICENSE`, first test.

#### Removed
- The `.temp` gitlink (a local reference clone committed by mistake); `.temp` is now gitignored.

**LLM usage:** none (no application LLM calls yet). Coding-assistant tokens (Claude Code) are not included.
