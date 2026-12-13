# Projects

A project joins the platform with one folder and no platform code changes.

## Add a project

1. Create `projects/<id>/project.yaml` (copy `projects/aq/project.yaml`). The folder name must equal `id`:
   lower-case letters, digits and `_`, starting with a letter, 2–31 characters.

    ```yaml
    id: noise
    title: Noise monitoring
    timestamp: ts            # payload key with the RFC 3339 time of a reading
    measurements:            # payload key: column in noise.measurements (short form)
      LAEQ: {column: laeq, unit: dB, min: 0, max: 140}   # or with unit and valid range
      LAMAX: lamax
    compress_after_days: 30
    # retention_days: 365
    ```

    Readings are stored **as sent** (raw, with `null` or a missing key as NULL). The valid range is applied on
    read: the view `<id>.valid_measurements` shows out-of-range values as NULL, and the scheduler and the
    dashboards read it. One bad sensor value therefore never drops a message, and nothing is lost if a range
    is later corrected. The unit and range are also written as the column comment.

2. Optionally add Grafana dashboards as `projects/<id>/*.json` (data source uid `platform-timescaledb`, tables
   `<id>.valid_measurements`, `<id>.measurements` and `<id>.forecasts`). They appear in the Grafana folder `<id>`.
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
  model_input: records                                # or frame (see below)
  output_field: co2_ppm                               # response field with the values (records)
  interval_minutes: 15
  memory_mb: 1024
  # Only for models without `forecaster_spec` metadata:
  # inputs: [TEM, HUM, VOC]
  # frequency_minutes: 15
  # window: 36
  # horizon: 12
```

```bash
uv run mrh-services render-compose projects > compose.projects.yaml   # also checked in pre-commit and CI
```

**The model's settings travel with the model.** Log it with the MLflow metadata `forecaster_spec`:

```python
mlflow.pyfunc.log_model(..., metadata={"forecaster_spec": {
    "features": ["TEM", "HUM", "VOC"],   # payload keys, in training order
    "input_sequence_length": 36, "output_sequence_length": 12, "freq": "15min"}})
```

The scheduler asks the forecaster for these settings for every station, so a new `champion` with another window
needs no manifest change.

**What the model receives** (measurement names are payload keys, e.g. `TEM`; timestamps are timezone-aware
`datetime` objects, the step starts):

- `records`: `[{"station": "UTEC", "measurements": [{"timestamp": ..., "TEM": 21.0, ...}, ...]}]`, exactly
  `input_sequence_length` steps, oldest first. It returns a list with one response (a mapping or a pydantic
  object) whose `output_field` holds `output_sequence_length` numbers. This is aq_forecasting's
  `ForecastRequest` / `ForecastResponse`; MLflow checks the request against the model's type hints.
- `frame`: a pandas DataFrame (index: step times; columns: payload keys); it returns the numbers.

**The window.** The measurements of `<id>.valid_measurements` averaged per step (`time_bucket`), ending with the
last complete step. A station is skipped, and logged, while a step is missing, a value is NULL (missing or out
of range), or it has no model yet. Forecasts are stored per step in `<id>.forecasts` with `horizon` (1…n),
`window_end` (the last input step), `horizon_ts = window_end + horizon × step`, the value and the model version.

**The project's image.** If the models need the project's own package (as aq_forecasting does), build:

```dockerfile
FROM ghcr.io/multirh/mrh-services-forecaster:<platform tag>
USER root
# CPU-only builds of ML libraries keep the image small (e.g. PyTorch from its CPU package index).
RUN uv pip install --python /app/.venv/bin/python --no-cache "aq-forecasting==1.4.0"
USER app
```

and push it to GHCR as a **private** package. The generic image is enough for pyfunc models that only need
MLflow and pandas. Promotion: move `champion`; the forecaster loads the new version within a minute, with no
redeploy.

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
