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
