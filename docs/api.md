# Forecast API

`https://api.<DOMAIN>` serves the forecasts of every project, read-only. The interactive OpenAPI documentation is at
`https://api.<DOMAIN>/docs`.

## Keys

Every `/v1` request needs an API key in the `X-API-Key` header. The administrator creates one per client:

```bash
docker compose run --rm migrate api-key create partner-utec --project aq   # prints the key once
docker compose run --rm migrate api-key list                               # names, scopes, never the keys
docker compose run --rm migrate api-key revoke partner-utec                # stops working within a minute
```

- `--project` limits a key to some projects (repeatable); without it the key reads every project.
- The database stores only a SHA-256 hash of each key (`platform.api_keys`). A lost key cannot be shown again:
  revoke it and create a new one.
- **Rate limit:** `API_RATE_LIMIT_PER_MINUTE` requests per key and minute (default 60, set in `.env`). Beyond
  that the API answers `429` with a `Retry-After` header. Failed key checks are limited per client IP.

## Endpoints

| Request | Answer |
| --- | --- |
| `GET /v1/projects` | The projects this key may read, with their forecast targets |
| `GET /v1/{project}/stations` | Each station's last measurement (last 30 days) and last forecast |
| `GET /v1/{project}/forecast` | The latest forecast of every station, for the first target |
| `GET /v1/{project}/forecast?station=UTEC&target=co2` | The same for one station and target |
| `GET /v1/{project}/models` | The model version serving each station, with its promotion record |
| `GET /v1/{project}/models?history=true` | Every version served so far, newest first (promotions and rollbacks) |

```bash
curl -H "X-API-Key: $KEY" "https://api.<DOMAIN>/v1/aq/forecast?station=UTEC"
```

```json
{
  "project": "aq",
  "target": "co2",
  "unit": "ppm",
  "forecasts": [
    {
      "station": "UTEC",
      "issued_at": "2026-12-14T10:00:00Z",
      "window_end": "2026-12-14T09:45:00Z",
      "model": "aq-co2-UTEC",
      "version": "3",
      "steps": [
        {"horizon": 1, "time": "2026-12-14T10:00:00Z", "value": 617.0},
        {"horizon": 2, "time": "2026-12-14T10:15:00Z", "value": 619.0}
      ]
    }
  ]
}
```

- `window_end` is the start of the last input step. Step `horizon` forecasts the step starting at
  `window_end + horizon × step` (15 minutes for aq).
- `model` and `version` name the MLflow model version that made the forecast, so a promotion shows here.
- Times are UTC.

## Models

`/v1/{project}/models` lists, per station and target, the model version the scheduler last used, when it was first
and last used, and the version's shared MLflow tags: the promotion record (`promotion_mae_ppm`,
`promotion_persistence_mae_ppm`, `promotion_decision`, `promoted_at`, …) and the origin (`source_model_version`,
`published_at`, `git_commit`, …) written by aq_forecasting's `promote` and `publish` steps. Other tags (for
example local file paths) stay in MLflow.

```json
[{"station": "UTEC", "target": "co2", "model": "aq-co2-UTEC", "version": "3",
  "first_seen": "2026-12-13T21:30:00Z", "last_seen": "2026-12-14T10:00:00Z",
  "tags": {"promotion_mae_ppm": "59.184", "promotion_persistence_mae_ppm": "63.867", "source_model_version": "7"}}]
```

## Errors

| Status | Meaning |
| --- | --- |
| 401 | No key, or an unknown or revoked key |
| 403 | The key may not read this project |
| 404 | Unknown project, a project without forecasts, a target that is not forecast, or no forecast for the station |
| 422 | Invalid parameter (for example a station name with `/`) |
| 429 | Rate limit reached: wait `Retry-After` seconds |
| 500 | Internal error (details only in the API's log) |
