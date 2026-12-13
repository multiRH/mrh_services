"""Write measurements to `<project>.measurements` as the `ingest` role."""

import psycopg
from psycopg import sql

from mrh_services.ingestion.payload import Measurement


def insert_statement(measurement: Measurement) -> tuple[sql.Composed, list[object]]:
    """INSERT for one measurement; a repeated (station, time) is ignored, so redelivered messages are harmless."""
    columns = ["time", "station", *measurement.values]
    statement = sql.SQL("INSERT INTO {}.measurements ({}) VALUES ({}) ON CONFLICT (station, time) DO NOTHING").format(
        sql.Identifier(measurement.project),
        sql.SQL(", ").join(map(sql.Identifier, columns)),
        sql.SQL(", ").join(sql.Placeholder() * len(columns)),
    )
    return statement, [measurement.time, measurement.station, *measurement.values.values()]


class MeasurementWriter:
    """Keeps one autocommit connection and reopens it after a failure."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo
        self._conn: psycopg.Connection | None = None

    def write(self, measurement: Measurement) -> None:
        """Insert one row.

        Raises:
            psycopg.OperationalError: the database is unreachable (the connection is reopened next time).
            psycopg.Error: the row was refused, e.g. an unknown table before `migrate` ran.
        """
        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(self._conninfo, autocommit=True, connect_timeout=10)
        statement, params = insert_statement(measurement)
        try:
            self._conn.execute(statement, params)
        except psycopg.OperationalError:
            self._conn.close()
            raise
