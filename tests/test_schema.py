"""Tests of the schema statements and the migrate loop (with a fake connection)."""

from contextlib import contextmanager

from mrh_services.db.schema import (
    column_comment,
    compression_statements,
    migrate,
    platform_statements,
    schema_statements,
)
from mrh_services.projects.manifest import Project, Quantity


def render(statements):
    return [s.as_string() for s in statements]


def test_schema_statements(project):
    sql = render(schema_statements(project))
    assert sql[0] == 'CREATE SCHEMA IF NOT EXISTS "aq"'
    assert "PRIMARY KEY (station, time)" in sql[1]
    assert 'ALTER TABLE "aq".measurements ADD COLUMN IF NOT EXISTS "tem" double precision' in sql
    assert any("create_hypertable('aq.measurements'" in s for s in sql)
    assert any("remove_retention_policy('aq.measurements'" in s for s in sql)
    assert 'GRANT SELECT, INSERT ON "aq".measurements TO "ingest"' in sql
    assert 'GRANT SELECT ON "aq".valid_measurements TO "forecaster"' in sql
    assert 'GRANT SELECT ON "aq".measurements TO "forecaster"' not in sql  # the view only
    assert 'GRANT SELECT ON "aq".valid_measurements, "aq".forecasts, "aq".models TO "api"' in sql
    assert 'GRANT SELECT, INSERT, UPDATE ON "aq".models TO "forecaster"' in sql
    models = next(s for s in sql if "models (" in s)
    assert "tags jsonb NOT NULL DEFAULT '{}'" in models
    assert "PRIMARY KEY (station, target, model_name, model_version)" in models
    assert 'GRANT USAGE ON SCHEMA "aq" TO "ingest", "forecaster", "api", "grafana_ro"' in sql
    assert any('TO "grafana_ro"' in s for s in sql)
    forecasts = next(s for s in sql if "forecasts (" in s)
    assert "horizon smallint NOT NULL, window_end timestamptz NOT NULL" in forecasts
    assert "PRIMARY KEY (station, target, issued_at, horizon)" in forecasts


def test_valid_measurements_view_and_comments():
    project = Project(
        id="aq",
        title="x",
        measurements={
            "TEM": {"column": "tem", "unit": "°C"},
            "HUM": {"column": "hum", "unit": "%", "min": 0, "max": 100},
            "CO2": {"column": "co2", "min": 0},
        },
    )
    sql = render(schema_statements(project))
    drop = sql.index('DROP VIEW IF EXISTS "aq".valid_measurements')
    view = sql[drop + 1]
    assert view.startswith('CREATE VIEW "aq".valid_measurements AS SELECT time, station, "tem" AS "tem", ')
    assert 'CASE WHEN "hum" >= 0.0 AND "hum" <= 100.0 THEN "hum" END AS "hum"' in view
    assert 'CASE WHEN "co2" >= 0.0 THEN "co2" END AS "co2"' in view
    assert view.endswith('FROM "aq".measurements')
    assert sql.index(next(s for s in sql if "GRANT SELECT ON ALL TABLES" in s)) > drop  # the new view is granted
    assert """COMMENT ON COLUMN "aq".measurements."hum" IS 'payload key HUM; unit %; valid 0..100'""" in sql


def test_column_comment():
    assert column_comment(Quantity(column="co2"), "CO2") == "payload key CO2"
    assert column_comment(Quantity(column="co2", max=5000), "CO2") == "payload key CO2; valid ..5000"


def test_retention_policy():
    project = Project(id="aq", title="x", measurements={"A": "a"}, retention_days=90)
    sql = " ".join(render(schema_statements(project)))
    assert "add_retention_policy('aq.measurements', '90 days'::interval" in sql
    assert "remove_retention_policy" not in sql


def test_compression_statements(project):
    sql = render(compression_statements(project))
    assert "timescaledb.compress_segmentby = 'station'" in sql[0]
    assert "add_compression_policy('aq.measurements', '30 days'::interval" in sql[1]


class FakeCursor:
    def __init__(self, log, compression_enabled):
        self.log = log
        self.compression_enabled = compression_enabled
        self._row = None

    def execute(self, statement, params=None):
        text = statement.as_string()
        self.log.append(text)
        self._row = (self.compression_enabled,) if "compression_enabled" in text else None
        return self

    def fetchone(self):
        return self._row

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConnection:
    def __init__(self, compression_enabled=False):
        self.log = []
        self.transactions = 0
        self.compression_enabled = compression_enabled

    @contextmanager
    def transaction(self):
        self.transactions += 1
        yield

    def cursor(self):
        return FakeCursor(self.log, self.compression_enabled)


def test_migrate_enables_compression_once(project):
    fresh = FakeConnection(compression_enabled=False)
    migrate(fresh, {"aq": project})
    assert fresh.transactions == 2  # platform tables, then the project
    assert fresh.log[0] == "CREATE SCHEMA IF NOT EXISTS platform"
    assert any("add_compression_policy" in s for s in fresh.log)

    existing = FakeConnection(compression_enabled=True)
    migrate(existing, {"aq": project})
    assert not any("add_compression_policy" in s for s in existing.log)


def test_platform_statements():
    sql = render(platform_statements())
    assert "key_hash text NOT NULL UNIQUE" in sql[1]
    assert 'GRANT SELECT ON platform.api_keys TO "api"' in sql
