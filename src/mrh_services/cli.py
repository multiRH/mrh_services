"""Command line of the platform image: `mrh-services check | migrate | ingest`."""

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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mrh-services", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="validate the project manifests (no database needed)")
    check.add_argument("projects_dir", nargs="?", default="projects")
    check.set_defaults(func=_check)
    commands.add_parser("migrate", help="create or update every project's schema").set_defaults(func=_migrate)
    commands.add_parser("ingest", help="run the MQTT ingestion service").set_defaults(func=_ingest)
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
