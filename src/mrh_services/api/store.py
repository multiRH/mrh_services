"""Read-only database access of the API (role `api`): key hashes, stations and the latest forecasts."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

import psycopg
from psycopg import sql

from mrh_services.api.keys import ApiKey
from mrh_services.projects.manifest import Project

# Stations without a reading in this period are not listed (keeps the query on recent chunks).
STATION_PERIOD = timedelta(days=30)


@dataclass(frozen=True)
class ForecastRow:
    """One step of a stored forecast."""

    station: str
    issued_at: datetime
    window_end: datetime
    model_name: str
    model_version: str
    horizon: int
    horizon_ts: datetime
    value: float


@dataclass(frozen=True)
class ModelRow:
    """A model version served for a station and target, with its lineage and promotion tags."""

    station: str
    target: str
    model_name: str
    model_version: str
    tags: dict[str, str]
    first_seen: datetime
    last_seen: datetime


class ApiStore(Protocol):
    def key(self, key_hash: str) -> ApiKey | None: ...

    def stations(self, project: Project) -> dict[str, tuple[datetime | None, datetime | None]]: ...

    def latest_forecasts(self, project: Project, target: str, station: str | None) -> list[ForecastRow]: ...

    def models(self, project: Project, history: bool) -> list[ModelRow]: ...


class PostgresApiStore:
    """`ApiStore` on the platform database; one short connection per call."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(self._conninfo, autocommit=True, connect_timeout=10)

    def key(self, key_hash: str) -> ApiKey | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT name, projects FROM platform.api_keys WHERE key_hash = %s AND revoked_at IS NULL",
                (key_hash,),
            ).fetchone()
        return None if row is None else ApiKey(row[0], tuple(row[1]) if row[1] else None)

    def stations(self, project: Project) -> dict[str, tuple[datetime | None, datetime | None]]:
        """Station -> (last measurement, last forecast)."""
        schema = sql.Identifier(project.id)
        with self._connect() as conn:
            measured = dict(conn.execute(
                sql.SQL("SELECT station, max(time) FROM {}.valid_measurements "
                        "WHERE time > now() - %s GROUP BY station").format(schema),
                (STATION_PERIOD,),
            ).fetchall())  # fmt: skip
            forecast = dict(conn.execute(
                sql.SQL("SELECT station, max(issued_at) FROM {}.forecasts GROUP BY station").format(schema)
            ).fetchall())  # fmt: skip
        return {s: (measured.get(s), forecast.get(s)) for s in sorted(set(measured) | set(forecast))}

    def latest_forecasts(self, project: Project, target: str, station: str | None) -> list[ForecastRow]:
        with self._connect() as conn:
            rows = conn.execute(latest_forecasts_query(project), (target, station, station, target)).fetchall()
        return [ForecastRow(*row) for row in rows]

    def models(self, project: Project, history: bool) -> list[ModelRow]:
        with self._connect() as conn:
            rows = conn.execute(models_query(project, history)).fetchall()
        return [ModelRow(*row) for row in rows]


def models_query(project: Project, history: bool) -> sql.Composed:
    """Served model versions: the current one per station and target, or all with `history`."""
    columns = "station, target, model_name, model_version, tags, first_seen, last_seen"
    table = sql.SQL("{}.models").format(sql.Identifier(project.id))
    if history:
        return sql.SQL(f"SELECT {columns} FROM {{}} ORDER BY station, target, last_seen DESC").format(table)
    return sql.SQL(
        f"SELECT DISTINCT ON (station, target) {columns} FROM {{}} ORDER BY station, target, last_seen DESC"
    ).format(table)


def latest_forecasts_query(project: Project) -> sql.Composed:
    """Every step of each station's latest forecast for one target (params: target, station or NULL twice,
    target)."""
    return sql.SQL(
        "WITH latest AS (SELECT station, max(issued_at) AS issued_at FROM {schema}.forecasts "
        "WHERE target = %s AND (%s::text IS NULL OR station = %s) GROUP BY station) "
        "SELECT f.station, f.issued_at, f.window_end, f.model_name, f.model_version, f.horizon, f.horizon_ts, f.value "
        "FROM {schema}.forecasts f JOIN latest USING (station, issued_at) "
        "WHERE f.target = %s ORDER BY f.station, f.horizon"
    ).format(schema=sql.Identifier(project.id))
