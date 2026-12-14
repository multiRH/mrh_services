"""Platform scheduler: issue forecasts for every project with a `forecaster` section.

Every `interval_minutes` per project, for each station and target:

1. ask the project's forecaster which model version is served and what data it expects
   (`GET http://forecaster-<id>:8000/model-info`: window, horizon, step and inputs from the model's
   `forecaster_spec` metadata, else the manifest's fallback values), and record the version and its
   lineage/promotion tags in `<id>.models`;
2. read the window from `<id>.valid_measurements` (out-of-range values are NULL), averaged per step: exactly
   `window` steps, without gaps or missing values, ending with the last complete step;
3. call the forecaster (`POST /forecast`) and write one row per step to `<id>.forecasts`, with the horizon, the
   end of the window and the model version.

A station without a model or without a complete window is skipped; a failing station or target does not stop
the others. Reasons are logged.
"""

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

import psycopg
from psycopg import sql

from mrh_services.forecasting.contract import FORECASTER_PORT, ForecastRequest, ForecastResponse, ModelInfo
from mrh_services.projects.manifest import Project

log = logging.getLogger(__name__)

TICK_SECONDS = 30
HTTP_TIMEOUT_SECONDS = 60
STATION_LOOKBACK = timedelta(days=1)
# time_bucket's default origin for intervals without months: steps are aligned the same way here.
BUCKET_ORIGIN = datetime(2000, 1, 3, tzinfo=UTC)


def forecaster_url(project_id: str) -> str:
    """Address of a project's forecaster on the internal network (service name from `render-compose`)."""
    return f"http://forecaster-{project_id}:{FORECASTER_PORT}"


class NoModel(LookupError):
    """The forecaster has no model for this station and target (no registered model or alias yet)."""


class Store(Protocol):
    def stations(self, project: Project, since: datetime) -> list[str]: ...

    def window(self, project: Project, station: str, columns: list[str], step: timedelta,
               start: datetime, end: datetime) -> tuple[list[datetime], dict[str, list[float | None]]]: ...  # fmt: skip

    def save(self, project: Project, station: str, target: str, issued_at: datetime, window_end: datetime,
             step: timedelta, response: ForecastResponse) -> None: ...  # fmt: skip

    def record_model(self, project: Project, station: str, target: str, info: ModelInfo, seen: datetime) -> None: ...


Post = Callable[[str, ForecastRequest], ForecastResponse]
Info = Callable[[str, str, str], ModelInfo]


@dataclass
class RunResult:
    """Outcome of one project run, as `station/target` labels: forecast, skipped (no model or incomplete
    window) and failed."""

    forecast: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class WindowPlan:
    """What one model needs: input payload keys and their columns, window, horizon and step."""

    keys: list[str]
    columns: list[str]
    window: int
    horizon: int
    step: timedelta


def plan_window(project: Project, info: ModelInfo) -> WindowPlan:
    """Window settings from the model's spec, else from the manifest's fallback values."""
    fallback = project.forecaster
    assert fallback is not None
    spec = info.spec
    inputs = spec.inputs if spec else (fallback.inputs or list(project.measurements))
    window = spec.window if spec else fallback.window
    horizon = spec.horizon if spec else fallback.horizon
    minutes = (spec.frequency_minutes if spec else None) or fallback.frequency_minutes
    missing = [name for name, value in (("window", window), ("horizon", horizon), ("frequency_minutes", minutes))
               if value is None]  # fmt: skip
    if missing:
        raise ValueError(
            f"model {info.model} v{info.version} has no forecaster_spec metadata for {', '.join(missing)}, "
            "and the manifest sets no fallback"
        )
    try:
        keys = [project.key(name) for name in inputs]
    except KeyError as error:
        raise ValueError(f"model {info.model} v{info.version} needs an unknown measurement: {error}") from error
    assert window is not None and horizon is not None and minutes is not None
    return WindowPlan(keys, [project.column(k) for k in keys], window, horizon, timedelta(minutes=minutes))


def last_complete_step_end(now: datetime, step: timedelta) -> datetime:
    """End of the last complete step (aligned like `time_bucket`): the window's exclusive upper bound."""
    return BUCKET_ORIGIN + ((now - BUCKET_ORIGIN) // step) * step


def incomplete_reason(times: list[datetime], inputs: dict[str, list[float | None]], expected: list[datetime]) -> str:
    """Why a window cannot be used ('' when it is complete)."""
    if times != expected:
        missing = len(set(expected) - set(times))
        return f"{missing} of {len(expected)} steps missing up to {expected[-1].isoformat()}"
    gaps = [name for name, values in inputs.items() if any(v is None for v in values)]
    return f"missing or invalid values in {', '.join(gaps)}" if gaps else ""


def run_project(project: Project, store: Store, post: Post, info: Info, now: datetime) -> RunResult:
    """Forecast every station and target of one project once."""
    if project.forecaster is None:
        raise ValueError(f"project '{project.id}' has no forecaster")
    result = RunResult()
    url = forecaster_url(project.id)
    issued_at = now.replace(second=0, microsecond=0)
    for station in store.stations(project, now - STATION_LOOKBACK):
        for target in project.forecast_targets:
            label = f"{station}/{target}"
            try:
                model = info(url, station, target)
                try:
                    store.record_model(project, station, target, model, issued_at)
                except Exception as error:  # boundary: the record is informative; forecasting goes on
                    log.warning("%s/%s: model record not saved: %s", project.id, label, error)
                plan = plan_window(project, model)
                end = last_complete_step_end(now, plan.step)
                expected = [end - plan.step * k for k in range(plan.window, 0, -1)]
                times, values = store.window(project, station, plan.columns, plan.step, expected[0], end)
                reason = incomplete_reason(times, values, expected)
                if reason:
                    log.info("%s/%s: skipped, window not complete (%s)", project.id, label, reason)
                    result.skipped.append(label)
                    continue
                inputs = {
                    key: [float(v) for v in values[column] if v is not None]
                    for key, column in zip(plan.keys, plan.columns, strict=True)
                }
                request = ForecastRequest(station=station, target=target, horizon=plan.horizon, times=times,
                                          inputs=inputs)  # fmt: skip
                response = post(url, request)
                if len(response.values) != plan.horizon:
                    raise ValueError(f"{len(response.values)} values, expected {plan.horizon}")
                store.save(project, station, target, issued_at, times[-1], plan.step, response)
                result.forecast.append(label)
            except NoModel as error:
                log.info("%s/%s: skipped, no model (%s)", project.id, label, error)
                result.skipped.append(label)
            except Exception as error:  # boundary: one station/target failing must not stop the others
                log.error("%s/%s: forecast failed: %s", project.id, label, error)
                result.failed.append(label)
    log.info(
        "%s: %d forecast, %d skipped, %d failed",
        project.id, len(result.forecast), len(result.skipped), len(result.failed),
    )  # fmt: skip
    return result


def _http_json(req: urllib.request.Request) -> bytes:  # pragma: no cover - network
    """Send a request to a forecaster; 404 becomes NoModel, other HTTP errors a RuntimeError with the message."""
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        try:
            message = json.loads(error.read()).get("error", "")
        except ValueError:
            message = ""
        if error.code == 404:
            raise NoModel(message) from error
        raise RuntimeError(f"forecaster answered {error.code}: {message}") from error


def http_info(base_url: str, station: str, target: str) -> ModelInfo:  # pragma: no cover - network
    """Ask a forecaster which model it serves for a station and target."""
    query = urllib.parse.urlencode({"station": station, "target": target})
    return ModelInfo.model_validate_json(_http_json(urllib.request.Request(f"{base_url}/model-info?{query}")))


def http_post(base_url: str, request: ForecastRequest) -> ForecastResponse:  # pragma: no cover - network
    """Call a forecaster."""
    req = urllib.request.Request(
        f"{base_url}/forecast",
        data=request.model_dump_json().encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    return ForecastResponse.model_validate_json(_http_json(req))


class PostgresStore:
    """Reads `<id>.valid_measurements` and writes `<id>.forecasts` as the `forecaster` role."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(self._conninfo, autocommit=True, connect_timeout=10)

    def stations(self, project: Project, since: datetime) -> list[str]:
        query = sql.SQL("SELECT DISTINCT station FROM {}.valid_measurements WHERE time >= %s ORDER BY 1").format(
            sql.Identifier(project.id)
        )
        with self._connect() as conn:
            return [row[0] for row in conn.execute(query, (since,))]

    def window(self, project: Project, station: str, columns: list[str], step: timedelta,
               start: datetime, end: datetime) -> tuple[list[datetime], dict[str, list[float | None]]]:  # fmt: skip
        with self._connect() as conn:
            rows = conn.execute(window_query(project, columns), (step, station, start, end)).fetchall()
        return [row[0] for row in rows], {column: [row[i + 1] for row in rows] for i, column in enumerate(columns)}

    def save(self, project: Project, station: str, target: str, issued_at: datetime, window_end: datetime,
             step: timedelta, response: ForecastResponse) -> None:  # fmt: skip
        query = sql.SQL(
            "INSERT INTO {}.forecasts (issued_at, station, target, horizon, window_end, horizon_ts, value, "
            "model_name, model_version) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"
        ).format(sql.Identifier(project.id))
        rows = [
            (issued_at, station, target, h, window_end, window_end + step * h, value, response.model, response.version)
            for h, value in enumerate(response.values, start=1)
        ]
        with self._connect() as conn, conn.cursor() as cur:
            cur.executemany(query, rows)

    def record_model(self, project: Project, station: str, target: str, info: ModelInfo, seen: datetime) -> None:
        from psycopg.types.json import Jsonb

        with self._connect() as conn:
            conn.execute(
                record_model_query(project), (station, target, info.model, info.version, Jsonb(info.tags), seen, seen)
            )


def record_model_query(project: Project) -> sql.Composed:
    """Insert or refresh the served model version (params: station, target, name, version, tags, seen, seen)."""
    return sql.SQL(
        "INSERT INTO {}.models (station, target, model_name, model_version, tags, first_seen, last_seen) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (station, target, model_name, model_version) "
        "DO UPDATE SET tags = EXCLUDED.tags, last_seen = EXCLUDED.last_seen"
    ).format(sql.Identifier(project.id))


def window_query(project: Project, columns: list[str]) -> sql.Composed:
    """Steps of one station in `[start, end)`, oldest first: step start and the average of each column."""
    averages = sql.SQL(", ").join(sql.SQL("avg({})").format(sql.Identifier(c)) for c in columns)
    return sql.SQL(
        "SELECT time_bucket(%s, time) AS step, {} FROM {}.valid_measurements "
        "WHERE station = %s AND time >= %s AND time < %s GROUP BY step ORDER BY step"
    ).format(averages, sql.Identifier(project.id))


def due(project: Project, now: datetime, last_run: datetime | None) -> bool:
    """True when the project's interval boundary has passed since its last run (first run: at the boundary)."""
    spec = project.forecaster
    if spec is None:
        return False
    interval = timedelta(minutes=spec.interval_minutes)
    epoch = datetime(2000, 1, 1, tzinfo=UTC)
    boundary = epoch + ((now - epoch) // interval) * interval
    return last_run is None or last_run < boundary


def run_forever(projects: dict[str, Project], store: Store, post: Post = http_post,
                info: Info = http_info) -> None:  # pragma: no cover
    """Check every `TICK_SECONDS` which projects are due and run them."""
    last_runs: dict[str, datetime] = {}
    forecasting = {pid: p for pid, p in projects.items() if p.forecaster is not None}
    log.info("scheduler: projects with a forecaster: %s", ", ".join(forecasting) or "none")
    while True:
        now = datetime.now(UTC)
        for pid, project in forecasting.items():
            if due(project, now, last_runs.get(pid)):
                last_runs[pid] = now
                try:
                    run_project(project, store, post, info, now)
                except Exception as error:  # boundary: e.g. database down; retried at the next interval
                    log.error("%s: run failed: %s", pid, error)
        time.sleep(TICK_SECONDS)
