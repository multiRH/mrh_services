"""Tests of the ingestion service and the INSERT it builds (fake writer, no broker or database)."""

import json
from datetime import UTC, datetime

import psycopg
import pytest

from mrh_services.ingestion.payload import Measurement
from mrh_services.ingestion.service import MAX_BACKOFF_SECONDS, IngestionService
from mrh_services.ingestion.writer import MeasurementWriter, insert_statement

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
BODY = json.dumps({"ts": "2026-12-08T11:59:00Z", "CO2": 612}).encode()


class FakeWriter:
    def __init__(self, failures=()):
        self.failures = list(failures)
        self.rows = []

    def write(self, measurement):
        if self.failures:
            raise self.failures.pop(0)
        self.rows.append(measurement)


def service(project, writer, sleeps=None):
    sleep = (sleeps if sleeps is not None else []).append
    return IngestionService({"aq": project}, writer, now=lambda: NOW, sleep=sleep)


def test_valid_message_is_written(project):
    writer = FakeWriter()
    assert service(project, writer).handle("aq/PGB/measurements", BODY)
    assert writer.rows[0].values == {"co2": 612.0}


def test_invalid_message_is_rejected(project):
    writer = FakeWriter()
    assert not service(project, writer).handle("aq/PGB/measurements", b"{}")
    assert writer.rows == []


def test_retries_while_database_is_down(project):
    writer = FakeWriter(failures=[psycopg.OperationalError("down")] * 7)
    sleeps = []
    assert service(project, writer, sleeps).handle("aq/PGB/measurements", BODY)
    assert len(writer.rows) == 1
    assert sleeps == [1, 2, 4, 8, 16, MAX_BACKOFF_SECONDS, MAX_BACKOFF_SECONDS]


def test_refused_row_is_dropped(project):
    writer = FakeWriter(failures=[psycopg.errors.UndefinedTable("no table")])
    assert not service(project, writer).handle("aq/PGB/measurements", BODY)


def test_insert_statement():
    m = Measurement(project="aq", station="PGB", time=NOW, values={"tem": 21.0, "co2": 612.0})
    statement, params = insert_statement(m)
    assert statement.as_string() == (
        'INSERT INTO "aq".measurements ("time", "station", "tem", "co2") VALUES (%s, %s, %s, %s) '
        "ON CONFLICT (station, time) DO NOTHING"
    )
    assert params == [NOW, "PGB", 21.0, 612.0]


class FakeConn:
    def __init__(self, error=None):
        self.error = error
        self.closed = False
        self.executed = []

    def execute(self, statement, params):
        if self.error:
            raise self.error
        self.executed.append(params)

    def close(self):
        self.closed = True


def test_writer_reconnects_after_operational_error(monkeypatch):
    connections = [FakeConn(error=psycopg.OperationalError("gone")), FakeConn()]
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: connections.pop(0))
    writer = MeasurementWriter("postgresql://test")
    m = Measurement(project="aq", station="PGB", time=NOW, values={"co2": 1.0})
    with pytest.raises(psycopg.OperationalError):
        writer.write(m)
    writer.write(m)
    assert connections == []
