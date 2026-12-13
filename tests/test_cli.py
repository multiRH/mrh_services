"""Tests of the command line and the settings."""

from pathlib import Path

import pytest

from mrh_services import cli
from mrh_services.core.config import ConfigError, Settings

from .conftest import REPO_PROJECTS


def test_check_repo_projects(capsys):
    assert cli.main(["check", str(REPO_PROJECTS)]) == 0
    assert "ok   aq" in capsys.readouterr().out


def test_check_missing_folder(tmp_path, capsys):
    assert cli.main(["check", str(tmp_path / "nope")]) == 2
    assert "not found" in capsys.readouterr().err


def test_migrate_needs_database_url(monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert cli.main(["migrate"]) == 2
    assert "DATABASE_URL" in capsys.readouterr().err


def test_migrate_runs_with_connection(monkeypatch):
    import psycopg

    import mrh_services.db.schema as schema

    calls = []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setenv("PROJECTS_DIR", str(REPO_PROJECTS))
    monkeypatch.setattr(psycopg, "connect", lambda url: Conn())
    monkeypatch.setattr(schema, "migrate", lambda conn, projects: calls.append(sorted(projects)))
    assert cli.main(["migrate"]) == 0
    assert calls == [["aq"]]


def test_command_is_required():
    with pytest.raises(SystemExit):
        cli.main([])


def test_settings_from_env():
    s = Settings.from_env({"DATABASE_URL": "postgresql://x", "MQTT_PORT": "1884", "PROJECTS_DIR": "/projects"})
    assert (s.mqtt_port, s.projects_dir, s.mqtt_user) == (1884, Path("/projects"), "ingest")


@pytest.mark.parametrize("env", [{}, {"DATABASE_URL": " "}, {"DATABASE_URL": "x", "MQTT_PORT": "abc"}])
def test_settings_errors(env):
    with pytest.raises(ConfigError):
        Settings.from_env(env)
