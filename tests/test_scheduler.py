"""Tests of the scheduler (fake store and forecaster) and the generated compose services."""

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
import yaml

from mrh_services.forecasting.compose import GENERIC_IMAGE, forecaster_service, render
from mrh_services.forecasting.contract import ForecastResponse
from mrh_services.forecasting.scheduler import (
    PostgresStore,
    due,
    forecaster_url,
    horizon_times,
    run_project,
    window_query,
)
from mrh_services.projects.manifest import Project, load_projects

from .conftest import REPO_PROJECTS

NOW = datetime(2026, 12, 8, 12, 7, 30, tzinfo=UTC)
STEP = timedelta(minutes=5)


def make_project(**forecaster):
    spec = {"targets": ["co2"], "frequency_minutes": 5, "window": 3, "horizon": 2, **forecaster}
    return Project(id="aq", title="x", measurements={"CO2": "co2", "TEM": "tem"}, forecaster=spec)


class FakeStore:
    def __init__(self, windows):
        self.windows = windows  # station -> (times, inputs)
        self.saved = []

    def stations(self, project, since):
        return list(self.windows)

    def window(self, project, station):
        return self.windows[station]

    def save(self, project, station, target, issued_at, times, response):
        self.saved.append((station, target, issued_at, times, response.values))


def full_window(last=None):
    last = last or NOW.replace(minute=5, second=0)
    times = [last - STEP * 2, last - STEP, last]
    return times, {"co2": [400.0, 410.0, 420.0], "tem": [20.0, 20.0, 20.0]}


def test_run_project_forecasts_and_saves():
    store = FakeStore({"PGB": full_window()})
    calls = []

    def post(url, request):
        calls.append((url, request))
        return ForecastResponse(model="aq-co2-PGB", version="3", values=[421.0, 422.0])

    result = run_project(make_project(), store, post, NOW)
    assert result.forecast == ["PGB/co2"]
    url, request = calls[0]
    assert url == "http://forecaster-aq:8000"
    assert request.inputs["co2"] == [400.0, 410.0, 420.0]
    station, target, issued_at, times, values = store.saved[0]
    assert (station, target) == ("PGB", "co2")
    assert issued_at == NOW.replace(second=0)
    assert times == [datetime(2026, 12, 8, 12, 10, tzinfo=UTC), datetime(2026, 12, 8, 12, 15, tzinfo=UTC)]
    assert values == [421.0, 422.0]


def test_stations_fail_and_skip_on_their_own():
    short = full_window()[0][1:], {"co2": [1.0, 2.0], "tem": [1.0, 2.0]}
    gap = full_window()[0], {"co2": [1.0, None, 2.0], "tem": [1.0, 1.0, 1.0]}
    store = FakeStore({"SHORT": short, "GAP": gap, "BAD": full_window(), "OK": full_window()})

    def post(url, request):
        if request.station == "BAD":
            raise RuntimeError("forecaster answered 404")
        return ForecastResponse(model="m", version="1", values=[1.0, 2.0])

    result = run_project(make_project(), store, post, NOW)
    assert result.skipped == ["SHORT", "GAP"]
    assert result.failed == ["BAD/co2"]
    assert result.forecast == ["OK/co2"]


def test_wrong_number_of_values_fails():
    store = FakeStore({"PGB": full_window()})
    one_value = ForecastResponse(model="m", version="1", values=[1.0])
    result = run_project(make_project(), store, lambda u, r: one_value, NOW)
    assert result.failed == ["PGB/co2"] and store.saved == []


def test_run_project_needs_forecaster():
    with pytest.raises(ValueError, match="no forecaster"):
        run_project(Project(id="aq", title="x", measurements={"A": "a"}), FakeStore({}), None, NOW)


def test_horizon_times():
    assert horizon_times(NOW, 5, 2) == [NOW + STEP, NOW + 2 * STEP]


def test_due():
    project = make_project(interval_minutes=15)
    assert due(project, NOW, None)
    assert not due(project, NOW, datetime(2026, 12, 8, 12, 0, 10, tzinfo=UTC))  # already ran in this interval
    assert due(project, NOW, datetime(2026, 12, 8, 11, 59, tzinfo=UTC))
    assert not due(Project(id="aq", title="x", measurements={"A": "a"}), NOW, None)


def test_window_query():
    text = window_query(make_project(inputs=["co2"])).as_string()
    assert 'avg("co2") FROM "aq".measurements' in text
    assert "ORDER BY step DESC LIMIT %s" in text
    assert forecaster_url("aq") == "http://forecaster-aq:8000"


class FakeCursor:
    def __init__(self, log):
        self.log = log

    def executemany(self, query, rows):
        self.log.append(("many", query.as_string(), rows))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConn:
    def __init__(self, log, rows):
        self.log = log
        self.rows = rows

    def execute(self, query, params):
        self.log.append(("one", query.as_string(), params))
        return self

    def fetchall(self):
        return list(self.rows)

    def __iter__(self):
        return iter(self.rows)

    def cursor(self):
        return FakeCursor(self.log)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_postgres_store(monkeypatch):
    log = []
    t1, t2 = NOW - STEP, NOW
    rows = [(t2, 420.0, 20.0), (t1, 410.0, 19.0)]  # newest first, as the query returns them
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: FakeConn(log, rows))
    store = PostgresStore("postgresql://test")
    project = make_project()
    times, inputs = store.window(project, "PGB")
    assert times == [t1, t2]
    assert inputs == {"co2": [410.0, 420.0], "tem": [19.0, 20.0]}
    assert store.stations(project, NOW) == [t2, t1]  # first column of each row
    store.save(project, "PGB", "co2", NOW, [t1, t2], ForecastResponse(model="m", version="1", values=[1.0, 2.0]))
    kind, query, saved = log[-1]
    assert kind == "many" and 'INSERT INTO "aq".forecasts' in query
    assert saved[0] == (NOW, "PGB", "co2", t1, 1.0, "m", "1")


def test_compose_service_generic_and_project_image():
    generic = forecaster_service(make_project(memory_mb=512))
    assert generic["image"] == GENERIC_IMAGE
    assert generic["build"] == {"context": ".", "target": "forecaster"}
    assert generic["mem_limit"] == "512m"
    assert generic["environment"]["MODEL_TEMPLATE"] == "{project}-{target}-{station}"

    own = forecaster_service(make_project(image="ghcr.io/multirh/aq-forecasting-forecaster", tag="abc123"))
    assert own["image"] == "ghcr.io/multirh/aq-forecasting-forecaster:abc123"
    assert "build" not in own


def test_compose_service_needs_forecaster():
    with pytest.raises(ValueError, match="no forecaster"):
        forecaster_service(Project(id="aq", title="x", measurements={"A": "a"}))


def test_render_lists_only_projects_with_forecaster():
    plain = Project(id="noise", title="x", measurements={"A": "a"})
    text = render({"noise": plain, "aq": make_project()})
    services = yaml.safe_load(text)["services"]
    assert list(services) == ["forecaster-aq"]
    assert text.startswith("# Generated")


def test_committed_compose_projects_is_up_to_date():
    committed = (REPO_PROJECTS.parent / "compose.projects.yaml").read_text(encoding="utf-8")
    assert committed == render(load_projects(REPO_PROJECTS))
