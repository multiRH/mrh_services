"""Platform scheduler: issue forecasts for every project with a `forecaster` section.

Every `interval_minutes` per project, for each station with recent data: read the last `window` steps
(measurements averaged per `frequency_minutes`) from `<id>.measurements`, call the project's forecaster
(`POST http://forecaster-<id>:8000/forecast`) per target and write the steps to `<id>.forecasts`. Each station
and target fails on its own; the reason is logged and the others continue.
"""

import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

import psycopg
from psycopg import sql

from mrh_services.forecasting.contract import FORECASTER_PORT, ForecastRequest, ForecastResponse
from mrh_services.projects.manifest import Project

log = logging.getLogger(__name__)

TICK_SECONDS = 30
HTTP_TIMEOUT_SECONDS = 60


def forecaster_url(project_id: str) -> str:
    """Address of a project's forecaster on the internal network (service name from `render-compose`)."""
    return f"http://forecaster-{project_id}:{FORECASTER_PORT}"


class Store(Protocol):
    def stations(self, project: Project, since: datetime) -> list[str]: ...

    def window(self, project: Project, station: str) -> tuple[list[datetime], dict[str, list[float | None]]]: ...

    def save(self, project: Project, station: str, target: str, issued_at: datetime,
             times: list[datetime], response: ForecastResponse) -> None: ...  # fmt: skip


Post = Callable[[str, ForecastRequest], ForecastResponse]


@dataclass
class RunResult:
    """Outcome of one project run: stations/targets forecast, skipped (not enough data) and failed."""

    forecast: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def horizon_times(last: datetime, frequency_minutes: int, horizon: int) -> list[datetime]:
    """Start times of the forecast steps after the last input step."""
    step = timedelta(minutes=frequency_minutes)
    return [last + step * k for k in range(1, horizon + 1)]


def run_project(project: Project, store: Store, post: Post, now: datetime) -> RunResult:
    """Forecast every station and target of one project once."""
    spec = project.forecaster
    if spec is None:
        raise ValueError(f"project '{project.id}' has no forecaster")
    result = RunResult()
    lookback = timedelta(minutes=spec.frequency_minutes * spec.window * 2)
    issued_at = now.replace(second=0, microsecond=0)
    for station in store.stations(project, now - lookback):
        times, inputs = store.window(project, station)
        missing = [name for name, values in inputs.items() if any(v is None for v in values)]
        if len(times) < spec.window or missing:
            reason = f"{len(times)}/{spec.window} steps" + (f", gaps in {', '.join(missing)}" if missing else "")
            log.info("%s/%s: not enough data (%s)", project.id, station, reason)
            result.skipped.append(station)
            continue
        complete = {name: [float(v) for v in values if v is not None] for name, values in inputs.items()}
        for target in spec.targets:
            label = f"{station}/{target}"
            try:
                request = ForecastRequest(
                    station=station, target=target, horizon=spec.horizon, times=times, inputs=complete
                )
                response = post(forecaster_url(project.id), request)
                if len(response.values) != spec.horizon:
                    raise ValueError(f"{len(response.values)} values, expected {spec.horizon}")
                steps = horizon_times(times[-1], spec.frequency_minutes, spec.horizon)
                store.save(project, station, target, issued_at, steps, response)
                result.forecast.append(label)
            except Exception as error:  # boundary: one station/target failing must not stop the others
                log.error("%s/%s: forecast failed: %s", project.id, label, error)
                result.failed.append(label)
    log.info(
        "%s: %d forecast, %d skipped, %d failed",
        project.id, len(result.forecast), len(result.skipped), len(result.failed),
    )  # fmt: skip
    return result


def http_post(base_url: str, request: ForecastRequest) -> ForecastResponse:  # pragma: no cover - network
    """Call a forecaster; an HTTP error becomes a RuntimeError with the server's message."""
    data = request.model_dump_json().encode()
    req = urllib.request.Request(
        f"{base_url}/forecast", data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as response:
            return ForecastResponse.model_validate_json(response.read())
    except urllib.error.HTTPError as error:
        try:
            message = json.loads(error.read()).get("error", "")
        except ValueError:
            message = ""
        raise RuntimeError(f"forecaster answered {error.code}: {message}") from error


class PostgresStore:
    """Reads measurements and writes forecasts as the `forecaster` role."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(self._conninfo, autocommit=True, connect_timeout=10)

    def stations(self, project: Project, since: datetime) -> list[str]:
        query = sql.SQL("SELECT DISTINCT station FROM {}.measurements WHERE time >= %s ORDER BY 1").format(
            sql.Identifier(project.id)
        )
        with self._connect() as conn:
            return [row[0] for row in conn.execute(query, (since,))]

    def window(self, project: Project, station: str) -> tuple[list[datetime], dict[str, list[float | None]]]:
        query = window_query(project)
        spec = project.forecaster
        assert spec is not None
        with self._connect() as conn:
            rows = conn.execute(query, (spec.frequency_minutes, station, spec.window)).fetchall()
        rows.reverse()  # oldest first
        names = project.forecast_inputs
        return [row[0] for row in rows], {name: [row[i + 1] for row in rows] for i, name in enumerate(names)}

    def save(self, project: Project, station: str, target: str, issued_at: datetime,
             times: list[datetime], response: ForecastResponse) -> None:  # fmt: skip
        query = sql.SQL(
            "INSERT INTO {}.forecasts (issued_at, station, target, horizon_ts, value, model_name, model_version) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"
        ).format(sql.Identifier(project.id))
        rows = [
            (issued_at, station, target, ts, value, response.model, response.version)
            for ts, value in zip(times, response.values, strict=True)
        ]
        with self._connect() as conn, conn.cursor() as cur:
            cur.executemany(query, rows)


def window_query(project: Project) -> sql.Composed:
    """The last `window` steps of one station, newest first: step start and the average of each input."""
    averages = sql.SQL(", ").join(sql.SQL("avg({})").format(sql.Identifier(c)) for c in project.forecast_inputs)
    return sql.SQL(
        "SELECT time_bucket(make_interval(mins => %s), time) AS step, {} FROM {}.measurements "
        "WHERE station = %s GROUP BY step ORDER BY step DESC LIMIT %s"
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


def run_forever(projects: dict[str, Project], store: Store, post: Post = http_post) -> None:  # pragma: no cover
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
                    run_project(project, store, post, now)
                except Exception as error:  # boundary: e.g. database down; retried at the next interval
                    log.error("%s: run failed: %s", pid, error)
        time.sleep(TICK_SECONDS)
