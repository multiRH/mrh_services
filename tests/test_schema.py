"""Tests of the schema statements and the migrate loop (with a fake connection)."""

from contextlib import contextmanager

from mrh_services.db.schema import compression_statements, migrate, schema_statements
from mrh_services.projects.manifest import Project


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
    assert any('TO "grafana_ro"' in s for s in sql)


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
    assert fresh.transactions == 1
    assert any("add_compression_policy" in s for s in fresh.log)

    existing = FakeConnection(compression_enabled=True)
    migrate(existing, {"aq": project})
    assert not any("add_compression_policy" in s for s in existing.log)
