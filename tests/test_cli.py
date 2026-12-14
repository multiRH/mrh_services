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


def test_render_compose_prints(capsys):
    assert cli.main(["render-compose", str(REPO_PROJECTS)]) == 0
    assert capsys.readouterr().out.startswith("# Generated")


def test_render_compose_check(tmp_path, capsys):
    target = tmp_path / "compose.projects.yaml"
    assert cli.main(["render-compose", str(REPO_PROJECTS), "--check", str(target)]) == 1
    assert "out of date" in capsys.readouterr().err
    cli.main(["render-compose", str(REPO_PROJECTS)])
    target.write_text(capsys.readouterr().out, encoding="utf-8")
    assert cli.main(["render-compose", str(REPO_PROJECTS), "--check", str(target)]) == 0


def test_forecast_once(monkeypatch, write_manifest, capsys):
    import mrh_services.forecasting.scheduler as scheduler

    path = write_manifest(
        "aq",
        {
            "id": "aq",
            "title": "x",
            "measurements": {"CO2": "co2"},
            "forecaster": {"targets": ["co2"]},
        },
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setenv("PROJECTS_DIR", str(path.parents[1]))
    monkeypatch.setattr(scheduler, "run_project", lambda *a: scheduler.RunResult(forecast=["PGB/co2"]))
    assert cli.main(["forecast-once", "aq"]) == 0
    assert "PGB/co2" in capsys.readouterr().out
    monkeypatch.setattr(scheduler, "run_project", lambda *a: scheduler.RunResult(failed=["PGB/co2"]))
    assert cli.main(["forecast-once", "aq"]) == 1


def test_forecast_once_unknown_project(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setenv("PROJECTS_DIR", str(REPO_PROJECTS))
    assert cli.main(["forecast-once", "aq"]) == 2  # aq has no forecaster section yet
    assert "no forecaster" in capsys.readouterr().err


@pytest.fixture
def key_admin(monkeypatch):
    """api-key commands against fake key functions (no database)."""
    import psycopg

    import mrh_services.api.keys as keys

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    calls = []
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setenv("PROJECTS_DIR", str(REPO_PROJECTS))
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: Conn())

    def create(conn, name, projects):
        calls.append(("create", name, projects))
        if name == "taken":
            raise ValueError("a key named 'taken' exists already")
        return "mrh_secret"

    monkeypatch.setattr(keys, "create_key", create)
    monkeypatch.setattr(keys, "revoke_key", lambda conn, name: name == "partner")
    return calls


def test_api_key_create(key_admin, capsys):
    assert cli.main(["api-key", "create", "partner", "--project", "aq"]) == 0
    out = capsys.readouterr()
    assert out.out == "mrh_secret\n"  # only the key on stdout, for scripts
    assert "shown only now" in out.err
    assert key_admin == [("create", "partner", ["aq"])]


def test_api_key_create_errors(key_admin, capsys):
    assert cli.main(["api-key", "create", "partner", "--project", "nope"]) == 2
    assert "unknown projects: nope" in capsys.readouterr().err
    assert cli.main(["api-key", "create", "taken"]) == 2
    assert "exists already" in capsys.readouterr().err


def test_api_key_list_and_revoke(key_admin, monkeypatch, capsys):
    from datetime import UTC, datetime

    import mrh_services.api.keys as keys

    day = datetime(2026, 12, 14, tzinfo=UTC)
    monkeypatch.setattr(keys, "list_keys", lambda conn: [
        keys.KeyRecord("all", None, day, None), keys.KeyRecord("old", ("aq",), day, day)])  # fmt: skip
    assert cli.main(["api-key", "list"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "all\tall projects\tcreated 2026-12-14\tactive",
        "old\taq\tcreated 2026-12-14\trevoked 2026-12-14",
    ]
    assert cli.main(["api-key", "revoke", "partner"]) == 0
    assert cli.main(["api-key", "revoke", "unknown"]) == 1
    assert "no active key" in capsys.readouterr().err
