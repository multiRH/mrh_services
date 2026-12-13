# mrh_services

The shared platform of the multiRH projects: MQTTS ingestion from IoT stations, a time-series database, model
serving, a forecast API and a dashboard. Projects (starting with `aq_forecasting`) join through configuration,
without platform code changes. The same Docker Compose stack runs on a local VM and on a cloud VPS.

!!! note "Status"
    The platform is being built. So far: the design, the deployment set-up and the CI checks. The stack, the user
    guide and the architecture pages follow.

- [Deployment set-up](deployment-setup.md): one-time accounts, keys and secrets for automated deploys.
- [API reference](reference.md): generated from the docstrings in `src/`.
- [Changelog](changelog.md).
