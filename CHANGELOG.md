# Changelog

All notable changes are documented here, in the [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format,
one section per pull request, newest first.

## [Unreleased]

### Platform stack with multi-project ingestion (PR #2, not merged yet)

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
