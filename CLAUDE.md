# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`multiRH/mrh_services`: the shared **multi-project platform** for IoT ingestion, model serving, API and dashboard.
Projects (starting with `aq_forecasting`) join through config only (`projects/<id>/`), with no platform code
changes. It is one Docker Compose stack on one Linux VM, and the **same stack runs on a local VM and on a cloud
VPS** (4 vCPU, 6 GB RAM, 400 GB on a single SSD, KVM, Ubuntu 24.04).

**Phase 1 roadmap**, one PR each:

1. **Done (PR #2):** the stack (Caddy, Mosquitto, TimescaleDB, MLflow, Grafana, backups), the `migrate` and
   `ingestion` services driven by the manifests, the scripts, the smoke test and the docs.
2. **Done (PR #3):** forecasting. The scheduler, the generic forecaster image and the `forecaster-<id>`
   services generated from `project.yaml`, aligned with the aq_forecasting data contract.
3. **3b, this branch:** the forecast API (`/v1/{project}/…`, API keys, rate limits).
4. **After that:** image builds, `deploy.sh` and the Tailscale deploy workflow.

## Architecture (read several files to see it)

- **Python package (`src/mrh_services`).** `Dockerfile` builds two images:
  - target `platform` (`ghcr.io/multirh/mrh-services`) runs `check | render-compose | migrate | ingest | schedule |
    forecast-once | api | api-key` (`cli.py`);
  - target `forecaster` (`ghcr.io/multirh/mrh-services-forecaster`) installs the `forecaster` extra (MLflow skinny,
    pandas). It keeps `uv` so project images can add packages.

  The modules:
  - `projects/manifest.py` holds the `Project` pydantic model; a measurement is `KEY: column` or
    `KEY: {column, unit, min, max}` (`Quantity`). The project id becomes the schema name, the MQTT
    topic prefix and the Grafana folder, which is why it is restricted to `^[a-z][a-z0-9_]{1,30}$` and reserved
    names are refused.
  - `db/schema.py` contains `migrate`, which runs at **every start** and is additive and idempotent: it creates the
    schema and table, adds columns, makes the table a hypertable, sets the retention policy and grants access.
    Compression is enabled only when it is still off. It never drops or renames anything, so those changes need a
    manual migration.
  - `ingestion/payload.py` validates a message against its manifest. `writer.py` inserts with
    `ON CONFLICT (station, time) DO NOTHING`. `service.py` keeps a QoS 1 persistent session and, while the
    database is down, retries the current message forever with backoff. Only the paho loop (`run`) needs a real
    broker.
  - `forecasting/`:
    - `contract.py` is the HTTP contract between the scheduler and the forecasters (`POST /forecast`,
      `GET /health`, `GET /model-info`, port 8000).
    - `server.py` is the generic forecaster. It uses only the standard-library HTTP server, re-resolves the alias
      at most every 60 s, and loads models **by version** when the alias moves.
    - `scheduler.py` runs every `interval_minutes`. It reads the window per station (`time_bucket` averages),
      calls the forecaster and inserts into `<id>.forecasts`. Each station or target fails on its own.
    - `compose.py` renders **`compose.projects.yaml`, a committed file**. A pre-commit hook and a test check that
      it matches the manifests, so regenerate it with `uv run mrh-services render-compose projects >
      compose.projects.yaml`. `COMPOSE_FILE` in `.env` always includes it.
  - `api/`: the forecast API (`api` service, `api.<DOMAIN>`). `app.py` is the FastAPI app (`create_app` takes
    the projects, a store and a `RateLimiter`, so tests use fakes); `keys.py` creates, lists and revokes keys
    (`mrh-services api-key …`, run in the `migrate` container as `platform_admin`); keys are stored as SHA-256 in
    `platform.api_keys` (created by `migrate`) and cached 60 s by hash, so revocation takes up to a minute;
    `ratelimit.py` is an in-memory token bucket per key (one uvicorn process), failed key checks per client IP
    (uvicorn trusts Caddy's `X-Forwarded-For`).
- **Database.** `db/init/01-init.sh` runs only on an empty volume. It creates the roles (`platform_admin` owns
  the project schemas, `ingest` inserts measurements, `forecaster` reads measurements and writes forecasts, `api`
  reads forecasts, the valid-measurements view and key hashes,
  `grafana_ro` reads, `mlflow`). New roles in this file reach only fresh volumes; no production volume exists yet and the databases (`platform` with
  TimescaleDB, `mlflow`). The project schemas come from `migrate`, not from init scripts. Mounting `db/init`
  replaces the image's own init scripts, including timescaledb-tune, so Postgres is tuned with `-c` flags in
  `compose.yaml`.
- **MQTT.**
  - Users are named `<project>.<station>`. Each station gets an explicit ACL entry in the `mosquitto_auth` volume
    (`stations.acl`).
  - `mosquitto/start.sh` builds `acl` from `acl.base` plus `stations.acl` at every start. `add-station.sh` and
    `remove-station.sh` rebuild it and send `kill -HUP 1`.
  - No `pattern %u` ACL is used, because Mosquitto refuses `/` in `%u`.
  - The internal user `ingest` is recreated from `.env` at every start.
  - TLS: Caddy issues the `mqtt.` certificate. `start.sh` copies it (the directory depends on `CERT_ISSUER`), and
    a weekly timer restarts Mosquitto to load renewals.
- **Caddy hosts:** `dashboard.`, `mlflow.`, `api.` and `mqtt.` + `DOMAIN`.
  - MLflow logins live in `secrets/mlflow-users`, which Caddy imports into `basic_auth`.
  - Edit that file **in place** (same inode), because it is a single-file bind mount; `add-mlflow-user.sh` does
    this.
  - MLflow 3 checks the Host header (`--allowed-hosts` in `compose.yaml`).
- **Grafana:** `./projects` is mounted as the dashboards folder with `foldersFromFilesStructure`. Dashboards use
  the datasource uid `platform-timescaledb`.
- **Memory:** limits are sized for 6 GB (`docs/architecture.md`). The database has `oom_score_adj: -500`. A new
  service needs a `mem_limit`.

## Models (decided)

- **Training:** developers train locally, with a local MLflow for experiments and artifacts.
- **Promoted versions:** only these go to the platform MLflow (`https://mlflow.<DOMAIN>`, one Caddy login per
  developer). Their artifacts live in the `mlflow_artifacts` volume, served by MLflow itself (`--serve-artifacts`).
  No MinIO or S3 is needed.
- **Names and aliases:** one registered model per station, `<project>-<target>-<station>` (e.g. `aq-co2-UTEC`),
  with the aliases `challenger` (new candidate) and `champion` (served). Promotion is a recorded alias move by the
  project's promotion script, with metrics and who/when in tags. It needs no redeploy. Rollback points `champion`
  at the previous version.
- **Serving (built in 3a):**
  - Each project's **forecaster runs in the project's own image**, built `FROM` the generic forecaster image with
    the project's packages added. A project without extra packages uses the generic image (`image` and `tag`
    omitted in the manifest). The image holds no model.
  - The forecaster loads `models:/<name>/<version>` for the version `@champion` points to, over
    `http://mlflow:5000`.
  - Model I/O follows aq_forecasting's contract (`registry/schemas.py` there): `model_input: records` sends
    `[{station, measurements: [{timestamp: datetime, TEM: …}]}]` and reads `output_field` (e.g. `co2_ppm`) from
    the one response; `frame` sends a DataFrame. Names are **payload keys**, not columns.
  - Window, horizon, step and inputs come from the model's MLflow metadata `forecaster_spec` via
    `GET /model-info`; the manifest's values are only fallbacks. Windows must be gap-free and end at the last
    complete step (`time_bucket` origin 2000-01-03).
  - Readings are stored raw; manifest `min`/`max` apply on read in the view `<id>.valid_measurements` (recreated
    by `migrate`). The `forecaster` role reads only that view.
  - The platform scheduler, not the project image, touches the database. The forecast API (3b) only reads it.
  - `project.yaml` pins the image tag; code changes arrive as a reviewed tag bump.
  - Not built yet: checking the model's pinned package version against the image.
- **What lives in `aq_forecasting`:** the pyfunc packaging, the lineage tags and the `publish` / `promote` steps
  (PR #10 there): `publish` copies one local version to the platform MLflow as `challenger` (~1 MB); `promote`
  compares it with `champion` (MAE vs persistence, ≥ 2 % better) and moves the alias, writing `promotion_*` tags.
- **Tags on the platform:** the forecaster passes the version's shared tags (`SHARED_TAGS` / prefixes
  `promotion_`, `promoted_`, `source_` in `forecasting/contract.py`) in `/model-info`; the scheduler records them
  in `<id>.models` (served versions history); the API serves them at `/v1/{project}/models`. Other tags stay in
  MLflow (they may hold local paths); `source_tracking_uri` (the workstation address) is dropped too.
- **Not on the VPS:** no training (the old `trainer` profile was dropped) and no model files in git.

## Reference: `.temp/environment_infra/`

This is a local clone of `multiRH/environment_infra`, the single-project predecessor; it is gitignored here.
Most patterns were ported from it. Its `git` commands act on that repo, not this one. Don't edit it.

## Requirements and constraints (from the task brief)

- **Ports:** only 80/443 (Caddy) and 8883 (MQTTS) are public; the database is never exposed. Ports published by
  Docker bypass ufw.
- **Reproducible from the repo:** no manual server edits.
- **Deploys and environments:** deploys are by image tag, and the previous tag is kept for rollback. Staging is
  the CI stack or the local VM; production is the VPS.
- **Terraform/OpenTofu:** ask the user which cloud provider to target before writing any.
- **Never commit** `.env`, `secrets/`, certificates (`local-ca.crt`), backups or model files.
- **Acceptance test:** a new project shows data in the database, `/v1/{project}/forecast` and dashboard panels,
  with no platform code changes.

## Workflow

- **GitHub:** the remote is `origin` = `multiRH/mrh_services` (public). Work on feature branches, open PRs with
  `gh`, and ask before pushing. `main` is protected by the ruleset `protect-main`.
- **Required checks:** `lint`, `test (ubuntu-latest)`, `test (windows-latest)` and `docs`
  (`.github/workflows/ci.yml`).
  - Renaming a job or a matrix value blocks merging until the ruleset is updated.
  - `smoke` (the full stack plus `scripts/smoke-test.sh`) runs on every PR but is not required yet. It copies the
    CI-only `tests/smoke/project.yaml` to `projects/smoke/` and regenerates `compose.projects.yaml`. That tests the
    forecasting chain end to end with the generic forecaster and a model-from-code; the model is not pickled,
    because MLflow's image runs Python 3.11 and ours 3.12.
  - `lint` runs pre-commit with `SKIP=pytest,docs`. The hooks include shellcheck, `scripts/check-compose.sh` and
    `mrh-services check projects`.
  - Tests run on Windows too, so they must need no Docker and no network.
- **Commits:** [Conventional Commits](https://www.conventionalcommits.org) with an imperative subject
  (`feat: add the forecast API`, `fix(smoke): pass stdin`); types feat, fix, docs, refactor, test, ci, build, chore,
  perf, style, revert. A commit-msg hook enforces it (`uv run pre-commit install` installs it); CI cannot check it.
- **Licensing:** REUSE. `REUSE.toml` covers every file (MIT, "2026 multiRH project"); the `reuse-lint-file` hook
  fails on a file it does not cover. A file under another licence needs its own annotation there.
- **Stage files explicitly** (`git add -u` or paths), never `git add -A`: `.tmp/` holds local handoff material from
  aq_forecasting and must stay out of commits (it is gitignored now, but other local folders may not be).
- **Docs:** MkDocs `readthedocs` theme with mkdocstrings, on GitHub Pages (`https://multirh.github.io/mrh_services/`).
  - Strict mode rejects links to files outside `docs/`, so use GitHub URLs for those. Keep `mkdocs<2`.
  - Update `docs/user-guide.md` and the short README guide together.
- **Line endings:** `.gitattributes` forces LF. The developer machine is Windows with `core.autocrlf=true`, and
  scripts set `MSYS_NO_PATHCONV=1` for Git Bash. Docker Desktop is installed, but its engine is often stopped, so
  rely on CI's `smoke` job for the stack.
- **New required variables:** add them to `.env.example`, `scripts/init-env.sh` and the dummy values in
  `scripts/check-compose.sh`.

## CI/CD and deployment (decided, PR 3)

GitHub Actions deploys over **Tailscale + SSH** to the local VM and the VPS.

1. **Project repos:** CI pushes `ghcr.io/multirh/<project>-…:<sha>` (a private package), then opens a tag-bump PR
   here using a GitHub App token.
2. **This repo:** on merge, CI builds `mrh-services:<sha>`, then the GitHub Environments `local` and `production`
   each run `deploy.sh <sha>`: `git checkout` → `docker compose pull` → `up -d --wait` → `smoke-test.sh`, with an
   automatic rollback on failure. The local deploy does not block production.
3. **Network:** the job joins the tailnet as an ephemeral `tag:ci` node; the machines are `tag:deploy`. The ACL
   allows port 22 only. The `deploy` user's key has a forced command that can only run `deploy.sh`. Port 22 on the
   VPS is closed to the internet.
4. **Manual setup:** `docs/deployment-setup.md` and `tailscale/policy.hujson`. Keep them in step with the
   workflows. Fallback if Tailscale is dropped: a pull agent. No self-hosted runners, because the repo is public.

## Commands

- `uv sync`: installs everything, including the default groups `dev` and `docs`.
- `uv run pre-commit run --all-files`: the same checks CI runs.
- `uv run python -m pytest`: all tests with coverage. One test:
  `uv run python -m pytest tests/test_payload.py::test_valid_message`.
- `uv run mrh-services check projects`: validates the manifests.
- `uv run mrh-services render-compose projects > compose.projects.yaml`: run after changing a `forecaster`
  section.
- `uv run mkdocs serve` previews the docs; `uv run mkdocs build --strict` is the CI check.
- **The stack, on a Linux VM:**
  - `scripts/init-env.sh localhost` (cloud: `<ip-with-dashes>.sslip.io EMAIL`) creates `.env` and `secrets/`.
  - `docker compose up -d --build --wait`, then `scripts/smoke-test.sh`.
  - `scripts/add-station.sh PROJECT STATION`, `scripts/add-mlflow-user.sh USER [--remove]`.
  - `docker compose run --rm migrate api-key create NAME [--project P]` (also `list`, `revoke NAME`).
  - `docker compose down -v` deletes all data.

`setup_project.py` is the one-off bootstrap script that created the repo, not part of the platform.
