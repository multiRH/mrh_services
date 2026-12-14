"""The forecast API: `https://api.<DOMAIN>/v1/...`, behind Caddy, read-only.

Every `/v1` request needs the header `X-API-Key` (keys: `mrh-services api-key create`). A key may be limited to
some projects. Each key gets `API_RATE_LIMIT_PER_MINUTE` requests per minute (429 with `Retry-After` beyond);
failed key checks are limited per client IP. OpenAPI docs: `/docs`.
"""

import logging
import os
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Security
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel

from mrh_services.api.keys import ApiKey, hash_key
from mrh_services.api.ratelimit import RateLimiter
from mrh_services.api.store import ApiStore, ForecastRow
from mrh_services.forecasting.contract import COLUMN_PATTERN, STATION_PATTERN
from mrh_services.projects.manifest import PROJECT_ID_PATTERN, Project

log = logging.getLogger(__name__)

API_PORT = 8000
KEY_CACHE_SECONDS = 60.0  # a revoked key stops working within this time


class ProjectOut(BaseModel):
    id: str
    title: str
    targets: list[str]


class StationOut(BaseModel):
    station: str
    last_measurement: datetime | None
    last_forecast: datetime | None


class StepOut(BaseModel):
    horizon: int
    time: datetime
    value: float


class StationForecastOut(BaseModel):
    station: str
    issued_at: datetime
    window_end: datetime
    model: str
    version: str
    steps: list[StepOut]


class ForecastOut(BaseModel):
    project: str
    target: str
    unit: str | None
    forecasts: list[StationForecastOut]


class ModelOut(BaseModel):
    station: str
    target: str
    model: str
    version: str
    first_seen: datetime
    last_seen: datetime
    tags: dict[str, str]


class KeyCache:
    """Key lookups by hash, cached for `ttl` seconds (also misses, so random keys do not hit the database)."""

    def __init__(self, store: ApiStore, ttl: float = KEY_CACHE_SECONDS, clock: Callable[[], float] = time.monotonic):
        self._store = store
        self._ttl = ttl
        self._clock = clock
        self._entries: dict[str, tuple[ApiKey | None, float]] = {}
        self._lock = Lock()

    def get(self, key: str) -> ApiKey | None:
        digest = hash_key(key)
        now = self._clock()
        with self._lock:
            cached = self._entries.get(digest)
            if cached is not None and now - cached[1] < self._ttl:
                return cached[0]
        found = self._store.key(digest)
        with self._lock:
            if len(self._entries) > 10000:
                self._entries.clear()
            self._entries[digest] = (found, now)
        return found


def group_forecasts(rows: list[ForecastRow]) -> list[StationForecastOut]:
    out: dict[str, StationForecastOut] = {}
    for row in rows:
        entry = out.get(row.station)
        if entry is None:
            entry = out[row.station] = StationForecastOut(
                station=row.station, issued_at=row.issued_at, window_end=row.window_end, model=row.model_name,
                version=row.model_version, steps=[],
            )  # fmt: skip
        entry.steps.append(StepOut(horizon=row.horizon, time=row.horizon_ts, value=row.value))
    return list(out.values())


def create_app(projects: dict[str, Project], store: ApiStore, limiter: RateLimiter, keys: KeyCache | None = None
               ) -> FastAPI:  # fmt: skip
    """The API application (projects from the manifests, data from `store`)."""
    keys = keys or KeyCache(store)
    app = FastAPI(
        title="mrh_services forecast API",
        version="1",
        description="Forecasts of the multiRH projects. Send your key in the `X-API-Key` header.",
    )
    header = APIKeyHeader(name="X-API-Key", auto_error=False)

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def api_key(request: Request, key: Annotated[str | None, Security(header)]) -> ApiKey:
        found = keys.get(key) if key else None
        if found is None:
            allowed, retry = limiter.allow(f"ip:{client_ip(request)}")
            if not allowed:
                raise HTTPException(429, "too many failed requests", headers={"Retry-After": str(retry)})
            raise HTTPException(401, "missing or invalid API key (header X-API-Key)")
        allowed, retry = limiter.allow(f"key:{found.name}")
        if not allowed:
            raise HTTPException(429, f"rate limit of {limiter.per_minute} requests per minute",
                                headers={"Retry-After": str(retry)})  # fmt: skip
        return found

    Key = Annotated[ApiKey, Depends(api_key)]
    ProjectId = Annotated[str, PathParam(pattern=PROJECT_ID_PATTERN)]

    def project_for(project_id: str, key: ApiKey) -> Project:
        project = projects.get(project_id)
        if project is None:
            raise HTTPException(404, f"unknown project '{project_id}'")
        if not key.allows(project_id):
            raise HTTPException(403, f"this key may not read project '{project_id}'")
        return project

    @app.exception_handler(Exception)
    async def internal_error(request: Request, error: Exception) -> JSONResponse:  # boundary: no stack traces out
        log.exception("%s %s failed", request.method, request.url.path)
        return JSONResponse({"detail": "internal error"}, status_code=500)

    @app.get("/health", include_in_schema=False)
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/projects", summary="Projects this key may read")
    def list_projects(key: Key) -> list[ProjectOut]:
        return [ProjectOut(id=p.id, title=p.title, targets=p.forecast_targets)
                for p in projects.values() if key.allows(p.id)]  # fmt: skip

    @app.get("/v1/{project_id}/stations", summary="Stations with their last measurement and forecast")
    def list_stations(project_id: ProjectId, key: Key) -> list[StationOut]:
        project = project_for(project_id, key)
        return [StationOut(station=s, last_measurement=m, last_forecast=f)
                for s, (m, f) in store.stations(project).items()]  # fmt: skip

    @app.get("/v1/{project_id}/forecast", summary="Latest forecast of each station (or one station)")
    def forecast(
        project_id: ProjectId,
        key: Key,
        station: Annotated[str | None, Query(pattern=STATION_PATTERN)] = None,
        target: Annotated[str | None, Query(pattern=COLUMN_PATTERN, description="default: first target")] = None,
    ) -> ForecastOut:
        project = project_for(project_id, key)
        if not project.forecast_targets:
            raise HTTPException(404, f"project '{project_id}' has no forecasts")
        target = target or project.forecast_targets[0]
        if target not in project.forecast_targets:
            raise HTTPException(404, f"'{target}' is not forecast; targets: {', '.join(project.forecast_targets)}")
        rows = store.latest_forecasts(project, target, station)
        if station is not None and not rows:
            raise HTTPException(404, f"no forecast for station '{station}'")
        unit = project.measurements[project.key(target)].unit
        return ForecastOut(project=project_id, target=target, unit=unit, forecasts=group_forecasts(rows))

    @app.get("/v1/{project_id}/models", summary="Model version served per station, with promotion record")
    def list_models(
        project_id: ProjectId,
        key: Key,
        history: Annotated[bool, Query(description="all versions served, newest first")] = False,
    ) -> list[ModelOut]:
        project = project_for(project_id, key)
        return [
            ModelOut(station=m.station, target=m.target, model=m.model_name, version=m.model_version,
                     first_seen=m.first_seen, last_seen=m.last_seen, tags=m.tags)
            for m in store.models(project, history)
        ]  # fmt: skip

    return app


def main() -> None:  # pragma: no cover - started in the api container
    import uvicorn

    from mrh_services.api.store import PostgresApiStore
    from mrh_services.core.config import Settings
    from mrh_services.projects.manifest import load_projects

    settings = Settings.from_env()
    per_minute = int(os.environ.get("API_RATE_LIMIT_PER_MINUTE", "60"))
    app = create_app(load_projects(Path(settings.projects_dir)), PostgresApiStore(settings.database_url),
                     RateLimiter(per_minute))  # fmt: skip
    # Behind Caddy on the internal network: trust its X-Forwarded-For for the client IP.
    uvicorn.run(app, host="0.0.0.0", port=API_PORT, proxy_headers=True, forwarded_allow_ips="*", access_log=False)
