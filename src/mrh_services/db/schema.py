"""Create and update each project's schema from its manifest (the `migrate` command).

Changes are additive and idempotent, so `migrate` runs at every start of the stack:

- `CREATE SCHEMA` / `CREATE TABLE ... IF NOT EXISTS`, new measurement columns with `ADD COLUMN IF NOT EXISTS`,
  each with its unit and valid range as the column comment;
- the hypertable, its compression and the optional retention policy;
- the view `<id>.valid_measurements`: the raw readings with values outside the manifest's `min`/`max` as NULL
  (ranges are checked on read, not on insert); recreated at every start, it holds no data;
- `<id>.forecasts`, written by the platform scheduler (one row per station, target, issue time and step);
- `<id>.models`, written by the scheduler: each model version served per station and target, with its lineage and
  promotion tags and when it was first and last seen;
- grants: `ingest` inserts measurements, `forecaster` reads the view and writes forecasts, `api` reads the view
  and the forecasts, `grafana_ro` reads;
- once for the platform: the schema `platform` with `platform.api_keys` (key hashes, read by `api`).

Columns are never dropped or renamed here: a removed measurement stays in the table. Changing the compression
interval of an existing project needs a manual `remove_compression_policy` first.
"""

import logging

import psycopg
from psycopg import sql

from mrh_services.projects.manifest import Project, Quantity

log = logging.getLogger(__name__)

INGEST_ROLE = "ingest"
FORECASTER_ROLE = "forecaster"
API_ROLE = "api"
DASHBOARD_ROLE = "grafana_ro"


def _table(project: Project) -> sql.Composed:
    return sql.SQL("{}.measurements").format(sql.Identifier(project.id))


def _regclass(project: Project) -> sql.Literal:
    # The id matches PROJECT_ID_PATTERN (lower-case letters, digits, _), so it needs no quoting.
    return sql.Literal(f"{project.id}.measurements")


def valid_expression(quantity: Quantity) -> sql.Composable:
    """The column, or NULL when its value is outside the quantity's range."""
    column = sql.Identifier(quantity.column)
    checks = []
    if quantity.min is not None:
        checks.append(sql.SQL("{} >= {}").format(column, sql.Literal(quantity.min)))
    if quantity.max is not None:
        checks.append(sql.SQL("{} <= {}").format(column, sql.Literal(quantity.max)))
    if not checks:
        return column
    return sql.SQL("CASE WHEN {} THEN {} END").format(sql.SQL(" AND ").join(checks), column)


def column_comment(quantity: Quantity, key: str) -> str:
    """Comment of a measurement column: payload key, unit and valid range."""
    parts = [f"payload key {key}"]
    if quantity.unit:
        parts.append(f"unit {quantity.unit}")
    if quantity.min is not None or quantity.max is not None:
        low = "" if quantity.min is None else f"{quantity.min:g}"
        high = "" if quantity.max is None else f"{quantity.max:g}"
        parts.append(f"valid {low}..{high}")
    return "; ".join(parts)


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
    for key, quantity in project.measurements.items():
        column = sql.Identifier(quantity.column)
        statements += [
            sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS {} double precision").format(table, column),
            sql.SQL("COMMENT ON COLUMN {}.{} IS {}").format(table, column, sql.Literal(column_comment(quantity, key))),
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
    valid = sql.SQL("{}.valid_measurements").format(schema)
    columns = sql.SQL(", ").join(
        sql.SQL("{} AS {}").format(valid_expression(q), sql.Identifier(q.column)) for q in project.measurements.values()
    )
    forecasts = sql.SQL("{}.forecasts").format(schema)
    models = sql.SQL("{}.models").format(schema)
    statements += [
        sql.SQL("DROP VIEW IF EXISTS {}").format(valid),
        sql.SQL("CREATE VIEW {} AS SELECT time, station, {} FROM {}").format(valid, columns, table),
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {} ("
            "issued_at timestamptz NOT NULL, station text NOT NULL, target text NOT NULL, "
            "horizon smallint NOT NULL, window_end timestamptz NOT NULL, "
            "horizon_ts timestamptz NOT NULL, value double precision NOT NULL, "
            "model_name text NOT NULL, model_version text NOT NULL, "
            "PRIMARY KEY (station, target, issued_at, horizon))"
        ).format(forecasts),
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {} ("
            "station text NOT NULL, target text NOT NULL, model_name text NOT NULL, model_version text NOT NULL, "
            "tags jsonb NOT NULL DEFAULT '{{}}', first_seen timestamptz NOT NULL, last_seen timestamptz NOT NULL, "
            "PRIMARY KEY (station, target, model_name, model_version))"
        ).format(models),
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}, {}, {}, {}").format(
            schema,
            sql.Identifier(INGEST_ROLE),
            sql.Identifier(FORECASTER_ROLE),
            sql.Identifier(API_ROLE),
            sql.Identifier(DASHBOARD_ROLE),
        ),
        sql.SQL("GRANT SELECT, INSERT ON {} TO {}").format(table, sql.Identifier(INGEST_ROLE)),
        sql.SQL("GRANT SELECT ON {} TO {}").format(valid, sql.Identifier(FORECASTER_ROLE)),
        sql.SQL("GRANT SELECT, INSERT ON {} TO {}").format(forecasts, sql.Identifier(FORECASTER_ROLE)),
        sql.SQL("GRANT SELECT, INSERT, UPDATE ON {} TO {}").format(models, sql.Identifier(FORECASTER_ROLE)),
        sql.SQL("GRANT SELECT ON {}, {}, {} TO {}").format(valid, forecasts, models, sql.Identifier(API_ROLE)),
        sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(schema, sql.Identifier(DASHBOARD_ROLE)),
        sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA {} GRANT SELECT ON TABLES TO {}").format(
            schema, sql.Identifier(DASHBOARD_ROLE)
        ),
    ]
    return statements


def platform_statements() -> list[sql.Composable]:
    """The platform's own tables (schema `platform`): API keys, stored as SHA-256 hashes."""
    return [
        sql.SQL("CREATE SCHEMA IF NOT EXISTS platform"),
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS platform.api_keys ("
            "name text PRIMARY KEY, key_hash text NOT NULL UNIQUE, projects text[], "
            "created_at timestamptz NOT NULL DEFAULT now(), revoked_at timestamptz)"
        ),
        sql.SQL("GRANT USAGE ON SCHEMA platform TO {}").format(sql.Identifier(API_ROLE)),
        sql.SQL("GRANT SELECT ON platform.api_keys TO {}").format(sql.Identifier(API_ROLE)),
    ]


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
    """Apply the platform tables, then the schema of every project, one transaction each."""
    with conn.transaction(), conn.cursor() as cur:
        for statement in platform_statements():
            cur.execute(statement)
    for project in projects.values():
        with conn.transaction(), conn.cursor() as cur:
            for statement in schema_statements(project):
                cur.execute(statement)
            row = cur.execute(COMPRESSION_ENABLED, (project.id,)).fetchone()
            if not (row and row[0]):
                for statement in compression_statements(project):
                    cur.execute(statement)
        log.info("schema of project '%s' is up to date", project.id)
