"""Command line of the platform images: `mrh-services check | render-compose | migrate | ingest | schedule |
forecast-once | forecaster | api | api-key`."""

import argparse
import logging
import sys
from datetime import timedelta
from pathlib import Path

from mrh_services.core.config import ConfigError, Settings
from mrh_services.projects.manifest import ManifestError, load_projects

log = logging.getLogger("mrh_services")


def _check(args: argparse.Namespace) -> int:
    projects = load_projects(Path(args.projects_dir))
    for project in projects.values():
        print(f"ok   {project.id}: {project.title} ({len(project.measurements)} measurements)")
    return 0


def _migrate(_args: argparse.Namespace) -> int:
    import psycopg

    from mrh_services.db.schema import migrate

    settings = Settings.from_env()
    projects = load_projects(settings.projects_dir)
    with psycopg.connect(settings.database_url) as conn:
        migrate(conn, projects)
    return 0


def _ingest(_args: argparse.Namespace) -> int:  # pragma: no cover - runs until stopped
    from mrh_services.ingestion.service import IngestionService, run
    from mrh_services.ingestion.writer import MeasurementWriter

    settings = Settings.from_env()
    projects = load_projects(settings.projects_dir)
    log.info("projects: %s", ", ".join(projects))
    service = IngestionService(
        projects, MeasurementWriter(settings.database_url), timedelta(seconds=settings.max_future_seconds)
    )
    run(settings, service)
    return 0


def _render_compose(args: argparse.Namespace) -> int:
    from mrh_services.forecasting.compose import render

    text = render(load_projects(Path(args.projects_dir)))
    if args.check is None:
        sys.stdout.buffer.write(text.encode())  # LF on every OS (the file is committed)
        sys.stdout.flush()
        return 0
    current = Path(args.check).read_text(encoding="utf-8") if Path(args.check).exists() else ""
    if current != text:
        print(
            f"error: {args.check} is out of date; run: mrh-services render-compose {args.projects_dir} > {args.check}",
            file=sys.stderr,
        )
        return 1
    print(f"ok   {args.check} matches the manifests")
    return 0


def _forecast_settings() -> tuple[Settings, dict]:
    settings = Settings.from_env()
    return settings, load_projects(settings.projects_dir)


def _schedule(_args: argparse.Namespace) -> int:  # pragma: no cover - runs until stopped
    from mrh_services.forecasting.scheduler import PostgresStore, run_forever

    settings, projects = _forecast_settings()
    run_forever(projects, PostgresStore(settings.database_url))
    return 0


def _forecast_once(args: argparse.Namespace) -> int:
    from datetime import UTC, datetime

    from mrh_services.forecasting.scheduler import PostgresStore, http_info, http_post, run_project

    settings, projects = _forecast_settings()
    project = projects.get(args.project)
    if project is None or project.forecaster is None:
        print(f"error: project '{args.project}' does not exist or has no forecaster", file=sys.stderr)
        return 2
    result = run_project(project, PostgresStore(settings.database_url), http_post, http_info, datetime.now(UTC))
    print(f"forecast: {result.forecast}, skipped: {result.skipped}, failed: {result.failed}")
    return 1 if result.failed else 0


def _forecaster(_args: argparse.Namespace) -> int:  # pragma: no cover - started in the forecaster container
    from mrh_services.forecasting.server import main as serve

    serve()
    return 0


def _api(_args: argparse.Namespace) -> int:  # pragma: no cover - runs until stopped
    from mrh_services.api.app import main as serve

    serve()
    return 0


def _api_key(args: argparse.Namespace) -> int:
    import psycopg

    from mrh_services.api.keys import create_key, list_keys, revoke_key

    settings = Settings.from_env()
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        if args.action == "create":
            projects = load_projects(settings.projects_dir)
            unknown = sorted(set(args.project or ()) - set(projects))
            if unknown:
                print(f"error: unknown projects: {', '.join(unknown)}", file=sys.stderr)
                return 2
            try:
                key = create_key(conn, args.name, args.project)
            except ValueError as error:
                print(f"error: {error}", file=sys.stderr)
                return 2
            scope = ", ".join(args.project) if args.project else "all projects"
            print(f"key '{args.name}' ({scope}); shown only now, store it safely:", file=sys.stderr)
            print(key)
        elif args.action == "list":
            for record in list_keys(conn):
                scope = ", ".join(record.projects) if record.projects else "all projects"
                state = f"revoked {record.revoked_at:%Y-%m-%d}" if record.revoked_at else "active"
                print(f"{record.name}\t{scope}\tcreated {record.created_at:%Y-%m-%d}\t{state}")
        elif not revoke_key(conn, args.name):
            print(f"error: no active key named '{args.name}'", file=sys.stderr)
            return 1
        else:
            print(f"revoked '{args.name}' (stops working within a minute)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mrh-services", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="validate the project manifests (no database needed)")
    check.add_argument("projects_dir", nargs="?", default="projects")
    check.set_defaults(func=_check)
    render_compose = commands.add_parser("render-compose", help="print compose.projects.yaml from the manifests")
    render_compose.add_argument("projects_dir", nargs="?", default="projects")
    render_compose.add_argument("--check", metavar="FILE", help="fail if FILE differs instead of printing")
    render_compose.set_defaults(func=_render_compose)
    commands.add_parser("migrate", help="create or update every project's schema").set_defaults(func=_migrate)
    commands.add_parser("ingest", help="run the MQTT ingestion service").set_defaults(func=_ingest)
    commands.add_parser("schedule", help="issue forecasts for every project, forever").set_defaults(func=_schedule)
    once = commands.add_parser("forecast-once", help="issue one round of forecasts for a project now")
    once.add_argument("project")
    once.set_defaults(func=_forecast_once)
    commands.add_parser("forecaster", help="serve MLflow models over HTTP (forecaster image)").set_defaults(
        func=_forecaster
    )
    commands.add_parser("api", help="serve the forecast API").set_defaults(func=_api)
    api_key = commands.add_parser("api-key", help="create, list or revoke API keys (as platform_admin)")
    api_key.set_defaults(func=_api_key)
    actions = api_key.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create", help="create a key and print it once")
    create.add_argument("name")
    create.add_argument("--project", action="append", help="limit the key to this project (repeatable)")
    actions.add_parser("list", help="list keys (never the keys themselves)")
    revoke = actions.add_parser("revoke", help="revoke a key")
    revoke.add_argument("name")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run a command; returns the process exit code (2 for configuration errors)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ConfigError, ManifestError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
