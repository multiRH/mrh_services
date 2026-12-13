# mrh_services

The shared platform of the multiRH projects: MQTTS ingestion from IoT stations, a time-series database, model
serving, a forecast API and a dashboard. Projects (starting with `aq_forecasting`) join through configuration,
without platform code changes. The same Docker Compose stack runs on a local VM and on a cloud VPS.

!!! note "Status"
    Phase 1 in progress. Running: the stack (MQTTS, multi-project ingestion, TimescaleDB, MLflow, Grafana,
    backups). Next: the per-project forecasters and the forecast API, then automated deploys.

- [User guide](user-guide.md): dashboard, connecting a station, publishing a model. No programming needed.
- [Architecture](architecture.md): services, data flow, security, memory limits.
- [Projects](projects.md): how a project joins with one folder.
- [VM set-up](vm-setup.md) and [Operations](operations.md): for administrators.
- [Deployment set-up](deployment-setup.md): one-time accounts, keys and secrets for automated deploys.
- [API reference](reference.md): generated from the docstrings in `src/`.
- [Changelog](changelog.md).
