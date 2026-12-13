# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`multiRH/mrh_services`: the shared **multi-project platform** for IoT ingestion, model serving, API and dashboard.
Projects (starting with `aq_forecasting`) are onboarded through config only, with no platform code changes.
Phase 1 is one Docker Compose stack on one Linux VM. The **same stack must run on a local VM and on a cloud VPS**
with a public IP (provider not chosen yet).

**Current state:** project tooling only: CI, pre-commit, the docs site and one test. No services exist yet.
`src/mrh_services/__init__.py` holds a placeholder `main()` behind the `mrh-services` script, and `README.md` is
empty. The runtime dependencies (streamlit, pandas, reportlab…) are
generic defaults from `setup_project.py`, not chosen for this platform. Review them before building on them.

## Reference implementation: `.temp/environment_infra/`

`.temp/environment_infra/` is a local clone of `multiRH/environment_infra` (its own git repo, gitignored here).
It is a working, tested **single-project** version of this platform for `aq_forecasting`, running on a local VM
or a cloud VPS. Read its `compose.yaml`, `scripts/` and `docs/architecture.md` before designing anything here,
and port its patterns instead of reinventing them:

- **One stack, two targets.**
  - Cloud: `scripts/init-env.sh <ip-with-dashes>.sslip.io EMAIL` gets Let's Encrypt certificates without buying a
    domain.
  - Local: `scripts/init-env.sh localhost` also writes `COMPOSE_FILE=compose.yaml:compose.local.yaml` and
    `CERT_ISSUER=local`. The override switches Caddy to `local_certs`, and `*.localhost` resolves to 127.0.0.1.
  - `init-env.sh` writes `.env` with random secrets (mode 600) for either case. `scripts/bootstrap-vm.sh`
    prepares a fresh Ubuntu VM (Docker, ufw, a weekly timer that reloads the MQTT certificate).
- **Host routing.** Caddy serves `<service>.$DOMAIN`. The `mqtt.` site block exists only so Caddy obtains a
  certificate. `mosquitto/start.sh` copies that certificate from the `caddy_data` volume, and the directory
  depends on `CERT_ISSUER`. Mosquitto reads it only at start, so `reload-mqtt-cert.sh` restarts it.
- **MQTT.**
  - TLS on 8883 is public. Plain 1883 is reachable only on the internal network, for internal consumers.
  - Each station logs in with its station ID as the user name, and the ACL is `pattern write aq/%u/measurements`.
  - `add-station.sh` edits the password file, then sends `kill -HUP 1` to Mosquitto.
  - The internal consumer user (`telegraf`) is reserved and recreated from `.env` at every start.
- **Database.**
  - One TimescaleDB instance holds the database `mlflow` and the database `aq`, with one role per client
    (`ingest` inserts, `grafana_ro` reads, `api` reads measurements and writes forecasts).
  - `db/init/` runs only on an empty volume, so schema changes need a migration. `schema.sql.in` keeps the `.in`
    suffix so the Postgres entrypoint doesn't run it twice.
  - Telegraf never creates tables.
- **Models** (port in step 2, see "Model serving" below; the smoke test's MLflow part waits until then too).
  - MLflow sits behind Caddy basic auth. The bcrypt hash in `.env` must be single-quoted because it contains `$`.
  - The custom `mlflow/Dockerfile` only adds psycopg and a non-root user.
  - MLflow 3 checks the Host header (`--allowed-hosts`), so any new host name must be added there.
  - The API loads `models:/<name>@champion`.
- **App images.** Pulled from GHCR by `APP_TAG`, under the compose profiles `app` (API) and `jobs` (trainer).
- **Operations.**
  - The `backup` service runs `pg_dumpall` and archives the artifacts daily.
  - `smoke-test.sh` checks the stack end to end: MQTTS → DB, the ACL is refused, MLflow login, run, registry and
    alias, and Grafana. CI runs it as the `smoke` job.
  - `check-compose.sh` validates both compose files with dummy values, so every new required variable must be
    added to it.
- **Portability.** Scripts set `MSYS_NO_PATHCONV=1` so they also work from Git Bash on Windows. Ports published
  by Docker bypass ufw, so publish only 80, 443 and 8883.
- **Docs.** MkDocs `readthedocs` theme (`mkdocs.yml`, `.github/workflows/pages.yml`), Mermaid through
  `fence_div_format`, a user guide for non-programmers in `docs/user-guide.md`, and a short version in the README.

**What changes here:**

| `environment_infra` (single project) | Here (multi-project) |
|---|---|
| Telegraf does the ingestion, with no custom code | A custom `ingestion` service reads project manifests (`project.yaml`: topics, schema, horizon, route) |
| One project | `api` (FastAPI) serves `/v1/{project}/...` with an API key per project and rate limits |
| Topics for one project | Per-project MQTT users and topic ACLs |
| One database schema | A per-project schema or a `project_id` column |
| No platform images | The platform's own images (ingestion, API) on GHCR: slim, non-root, deployed by tag |

**Model serving (decided):** the model is baked into a per-project image, never into the shared platform image.

- **Who builds it.** The project's own CI (e.g. `aq_forecasting`) builds
  `ghcr.io/multirh/<project>-api:<model-version>` with the model inside. Model files go into the image, never into
  git.
- **The image package must be private.** This repo is public, so a public package would expose the model. The VPS
  pulls with a read-only GHCR token.
- **What the platform does.** `project.yaml` pins that image tag, so promotion is a reviewed PR and rollback is a
  `git revert` or the previous tag. The platform `api` is a gateway: API keys, rate limits, and routing
  `/v1/{project}/…` to the project's container on the internal network. It never loads models itself.
- **Step 1, now (no MLflow server on the platform yet):** the project trains wherever it does today, and its CI
  copies the resulting model file into the image. Do not add MLflow to the stack yet.
- **Step 2, later:** add the MLflow server (ported from `environment_infra`). The project CI then downloads
  `models:/<name>/<version>` from it before building the image. The image layout, `project.yaml` and the gateway
  stay the same.

Do not edit `.temp/` as part of this project. Its `git` commands act on `environment_infra`, not on this repo.

## Requirements and constraints (from the task brief)

- **Ports:** only 80/443 (Caddy) and 8883 (MQTTS) are public. Everything else stays on a private Docker network,
  and the database is never exposed.
- **Reproducible from the repo:** no manual server edits. A new environment comes up with one documented
  sequence of commands.
- **Promotion and rollback:** promoting a model is a reviewed change to `project.yaml` (a pinned version or an
  alias), not a file copied to the server. Deploys are by image tag, and the previous tag is kept for rollback.
- **Environments:** at least `staging` (a local VM or compose) and `production`.
- **Terraform/OpenTofu:** ask the user which cloud provider to target before writing any.
- **Repo hygiene:** never commit secrets, certificates, model files, `.env` or backups. Prefer boring,
  well-documented tools.
- **Acceptance test:** onboarding a new project (manifest, MQTT credentials, published model, config PR) shows
  data in the database, working `/v1/{project}/forecast` and the dashboard panels, with no platform code changes.
- **Deliverables:** the compose stack, proxy and broker config, `.env.example`, Dockerfiles, GitHub Actions
  (build, test, deploy, rollback), a Terraform skeleton, backups, monitoring, a runbook in `docs/`, and a smoke test
  (publish a fake MQTT message, then check the DB write and the API response).

## Workflow

- **GitHub and PRs:** the remote is `origin` = `git@github.com:multiRH/mrh_services.git` (public). Work on feature
  branches, open PRs with `gh`, and ask before pushing.
- **Required checks on `main`:** `lint`, `test (ubuntu-latest)`, `test (windows-latest)` and `docs`, all from
  `.github/workflows/ci.yml`. These names must match the branch ruleset, so renaming a job or a matrix value blocks
  merging until the ruleset is updated.
  - `lint` runs pre-commit with `SKIP=pytest,docs`.
  - `test` runs pytest on both operating systems, so scripts and paths must also work on Windows.
  - `docs` runs `mkdocs build --strict`, the same command as `pages.yml`.
- **Docs:** MkDocs with the built-in `readthedocs` theme and mkdocstrings (`docs/reference.md`). The site is
  published on GitHub Pages (`https://multirh.github.io/mrh_services/`). `docs/changelog.md` includes `CHANGELOG.md`
  through snippets. Strict mode rejects links to files outside `docs/`, so link to them by their GitHub URL. Keep
  `mkdocs<2`.
- **Line endings:** `.gitattributes` forces LF and the `mixed-line-ending` hook enforces it. The developer machine
  is Windows with `core.autocrlf=true`.

## CI/CD and deployment (decided, not built yet)

Fully automated from merge to running containers. GitHub Actions pushes the deploy over **Tailscale + SSH** to both
the local VM and the cloud VPS.

1. **Project repo** (e.g. `aq_forecasting`): on merge, CI builds and pushes `ghcr.io/multirh/<project>-api:<sha>`
   (`GITHUB_TOKEN`, `packages: write`). It then opens a PR here that bumps the tag in `project.yaml`, using a
   GitHub App token. Renovate is the alternative for these bumps.
2. **This repo:** every PR, bump PRs included, runs pre-commit, `docker compose config` and the full stack plus
   smoke test on the runner. That ephemeral stack is the automated staging. On merge, CI builds the platform
   images (ingestion, API gateway) tagged `<sha>`, then deploys.
3. **Deploy jobs:** the GitHub Environments `local` and `production` each run `deploy.sh <sha>` on their machine:
   `git checkout <sha>` → `docker compose pull` → `up -d --wait` → `smoke-test.sh`. On failure, the script checks
   out the previous SHA, brings the stack back up and fails the job. Production depends only on CI. The local
   deploy runs in parallel and does not block it, because the local VM may be switched off.

**How the runner reaches the machines:**

- **Tailscale.** The GitHub job joins the tailnet as an ephemeral `tag:ci` node, through `tailscale/github-action`
  with OAuth client secrets. Both machines join as `tag:deploy`; tagged nodes don't expire. The ACL lets
  `tag:ci` reach `tag:deploy` on port 22 only. Tailscale needs only outbound connections, so it works behind NAT
  with no port forwarding.
- **SSH.** Plain OpenSSH over the tailnet, as a `deploy` user. Its key has a forced command in `authorized_keys`,
  so it can only run `deploy.sh`, never open a shell. Each Environment stores its own key, its Tailscale host name
  and its pinned `known_hosts`.
- **Machines.** `bootstrap-vm.sh` installs Docker, Tailscale (`--advertise-tags=tag:deploy`), the `deploy` user,
  and a read-only GHCR login (`read:packages`) for the private images. The repo lives at `/opt/mrh_services`, and
  `.env` comes from `init-env.sh` and stays on the machine; workflows never see the application secrets.
- **VPS firewall.** 80, 443 and 8883 are public. Port 22 is **closed to the internet**: reach the VPS through
  Tailscale. On the local VM (WSL 2 included), systemd must be enabled for Tailscale and Docker.
- **One-time manual set-up** (accounts, keys, secrets): `docs/deployment-setup.md`. Tailscale policy:
  `tailscale/policy.hujson`. Keep both in step with the workflows and secret names.
- **Fallback if Tailscale is dropped:** a pull agent, a systemd timer on each machine that deploys new commits on
  `main` and reports a commit status. No self-hosted runners: the repo is public.

## Commands

- `uv sync`: installs from `uv.lock`, including the default groups `dev` and `docs`. `uv add [--group dev] <pkg>`
  adds a dependency.
- `uv run pre-commit install` once, then `uv run pre-commit run --all-files`: the same checks CI runs.
- `uv run python -m pytest`: all tests, with coverage. One test:
  `uv run python -m pytest tests/test_entry_point.py::test_main_prints_greeting`.
- `uv run ruff check --fix`: lint and fix the Python code.
- `uv run mkdocs serve`: preview the docs locally. `uv run mkdocs build --strict` runs the same check as CI.
- `uv run streamlit skills --yes`: recreates `.claude/skills/developing-with-streamlit` and
  `.agents/skills/developing-with-streamlit`. Both are symlinks into `.venv` and break when `.venv` is rebuilt.

`setup_project.py` is the one-off bootstrap script, not part of the platform.
