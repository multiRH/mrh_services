"""Create and update each project's schema from its manifest (the `migrate` command).

Changes are additive and idempotent, so `migrate` runs at every start of the stack:

- `CREATE SCHEMA` / `CREATE TABLE ... IF NOT EXISTS`, new measurement columns with `ADD COLUMN IF NOT EXISTS`;
- the hypertable, its compression and the optional retention policy;
- `<id>.forecasts`, written by the platform scheduler (one row per station, target, issue time and step);
- grants: `ingest` inserts measurements, `forecaster` reads measurements and writes forecasts, `grafana_ro` reads.

Columns are never dropped or renamed here: a removed measurement stays in the table. Changing the compression
interval of an existing project needs a manual `remove_compression_policy` first.
"""

import logging

import psycopg
from psycopg import sql

from mrh_services.projects.manifest import Project

log = logging.getLogger(__name__)

INGEST_ROLE = "ingest"
FORECASTER_ROLE = "forecaster"
DASHBOARD_ROLE = "grafana_ro"


def _table(project: Project) -> sql.Composed:
    return sql.SQL("{}.measurements").format(sql.Identifier(project.id))


def _regclass(project: Project) -> sql.Literal:
    # The id matches PROJECT_ID_PATTERN (lower-case letters, digits, _), so it needs no quoting.
    return sql.Literal(f"{project.id}.measurements")


def schema_statements(project: Project) -> list[sql.Composable]:
    """Statements that create or update the schema of one project, in order (except compression)."""
    schema = sql.Identifier(project.id)
    table = _table(project)
    regclass = _regclass(project)
    statements: list[sql.Composable] = [
        sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(schema),
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {} ("
            "time timestamptz NOT NULL, station text NOT NULL, PRIMARY KEY (station, time))"
        ).format(table),
    ]
    statements += [
        sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS {} double precision").format(table, sql.Identifier(column))
        for column in project.measurements.values()
    ]
    statements.append(
        sql.SQL("SELECT create_hypertable({}, by_range('time', INTERVAL '7 days'), if_not_exists => TRUE)").format(
            regclass
        )
    )
    if project.retention_days is None:
        statements.append(sql.SQL("SELECT remove_retention_policy({}, if_exists => TRUE)").format(regclass))
    else:
        statements.append(
            sql.SQL("SELECT add_retention_policy({}, {}::interval, if_not_exists => TRUE)").format(
                regclass, sql.Literal(f"{project.retention_days} days")
            )
        )
    forecasts = sql.SQL("{}.forecasts").format(schema)
    statements += [
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {} ("
            "issued_at timestamptz NOT NULL, station text NOT NULL, target text NOT NULL, "
            "horizon_ts timestamptz NOT NULL, value double precision NOT NULL, "
            "model_name text NOT NULL, model_version text NOT NULL, "
            "PRIMARY KEY (station, target, issued_at, horizon_ts))"
        ).format(forecasts),
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}, {}, {}").format(
            schema, sql.Identifier(INGEST_ROLE), sql.Identifier(FORECASTER_ROLE), sql.Identifier(DASHBOARD_ROLE)
        ),
        sql.SQL("GRANT SELECT, INSERT ON {} TO {}").format(table, sql.Identifier(INGEST_ROLE)),
        sql.SQL("GRANT SELECT ON {} TO {}").format(table, sql.Identifier(FORECASTER_ROLE)),
        sql.SQL("GRANT SELECT, INSERT ON {} TO {}").format(forecasts, sql.Identifier(FORECASTER_ROLE)),
        sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(schema, sql.Identifier(DASHBOARD_ROLE)),
        sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA {} GRANT SELECT ON TABLES TO {}").format(
            schema, sql.Identifier(DASHBOARD_ROLE)
        ),
    ]
    return statements


def compression_statements(project: Project) -> list[sql.Composable]:
    """Statements that enable compression; run only while compression is still off."""
    regclass = _regclass(project)
    return [
        sql.SQL("ALTER TABLE {} SET (timescaledb.compress, timescaledb.compress_segmentby = 'station')").format(
            _table(project)
        ),
        sql.SQL("SELECT add_compression_policy({}, {}::interval, if_not_exists => TRUE)").format(
            regclass, sql.Literal(f"{project.compress_after_days} days")
        ),
    ]


COMPRESSION_ENABLED = sql.SQL(
    "SELECT compression_enabled FROM timescaledb_information.hypertables "
    "WHERE hypertable_schema = %s AND hypertable_name = 'measurements'"
)


def migrate(conn: psycopg.Connection, projects: dict[str, Project]) -> None:
    """Apply the schema of every project, one transaction per project."""
    for project in projects.values():
        with conn.transaction(), conn.cursor() as cur:
            for statement in schema_statements(project):
                cur.execute(statement)
            row = cur.execute(COMPRESSION_ENABLED, (project.id,)).fetchone()
            if not (row and row[0]):
                for statement in compression_statements(project):
                    cur.execute(statement)
        log.info("schema of project '%s' is up to date", project.id)
