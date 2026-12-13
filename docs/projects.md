# Projects

A project joins the platform with one folder and no platform code changes.

## Add a project

1. Create `projects/<id>/project.yaml` (copy `projects/aq/project.yaml`). The folder name must equal `id`:
   lower-case letters, digits and `_`, starting with a letter, 2–31 characters.

    ```yaml
    id: noise
    title: Noise monitoring
    timestamp: ts            # payload key with the RFC 3339 time of a reading
    measurements:            # payload key: column in noise.measurements
      LAEQ: laeq
      LAMAX: lamax
    compress_after_days: 30
    # retention_days: 365
    ```

2. Optionally add Grafana dashboards as `projects/<id>/*.json` (data source uid `platform-timescaledb`, tables
   `<id>.measurements`). They appear in the Grafana folder `<id>`.
3. Check locally: `uv run mrh-services check projects` (also a pre-commit hook and part of CI).
4. Open a pull request. After the merge and deploy, `migrate` creates the schema `<id>` and its table.
5. Create the station logins on the VM: `scripts/add-station.sh <id> <station>`.

## Add forecasts

Add a `forecaster` section to the manifest and regenerate the compose services:

```yaml
forecaster:
  image: ghcr.io/multirh/aq-forecasting-forecaster   # omit image and tag: generic forecaster image
  tag: "3f2c1ab"                                      # bumped by a reviewed PR
  model: "aq-{target}-{station}"                      # one registered MLflow model per station
  alias: champion
  targets: [co2]
  inputs: [tem, hum, voc, co2]                        # default: all measurement columns
  frequency_minutes: 5                                # step size (measurements averaged per step)
  window: 36                                          # input steps
  horizon: 12                                         # forecast steps
  interval_minutes: 15
  memory_mb: 1024
```

```bash
uv run mrh-services render-compose projects > compose.projects.yaml   # also checked in pre-commit and CI
```

**The project's image.** If the models need the project's own package (as aq_forecasting does), build:

```dockerfile
FROM ghcr.io/multirh/mrh-services-forecaster:<platform tag>
USER root
# CPU-only builds of ML libraries keep the image small (e.g. PyTorch from its CPU package index).
RUN uv pip install --python /app/.venv/bin/python --no-cache "aq-forecasting==1.4.0"
USER app
```

and push it to GHCR as a **private** package. The generic image needs nothing else for pyfunc models that only use
what MLflow and pandas provide.

**The model.** Log it to the platform MLflow as a pyfunc that takes a DataFrame (index: step times, oldest first;
columns: `inputs`) and returns `horizon` numbers. Register it as `model` with the station filled in, and move
`champion` with the promotion step. The forecaster picks up a new `champion` within a minute; no redeploy.

**Own server instead of the generic one.** A project image may run its own server if it honours the contract in
[`mrh_services.forecasting.contract`](reference.md) on port 8000: `POST /forecast`, `GET /health`,
`GET /model-info`.

## Change a project

- **New measurement**: add it to `measurements`; `migrate` adds the column at the next start.
- **Removed measurement**: remove it from `measurements`; ingestion stops storing it, the column and its data stay.
- **Rename** a column or **change** `compress_after_days` of an existing project: needs a manual migration (SQL
  on the VM); `migrate` only adds.
- **Retention**: setting or removing `retention_days` takes effect at the next start.

## Station payload

Topic `<id>/<station>/measurements`, station IDs with letters, digits, `_` and `-` (at most 64), payload a JSON
object of at most 16 KB:

```json
{"ts": "2026-12-08T12:00:00Z", "TEM": 21.4, "HUM": 41.0, "VOC": 102, "CO2": 612}
```

Values must be numbers (or `null` to skip one); unknown keys are ignored; a reading needs at least one known
measurement and a time with a time zone, at most 5 minutes in the future.
