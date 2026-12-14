"""Tests of the scheduler (fake store, forecaster and model info) and the generated compose services."""

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
import yaml

from mrh_services.forecasting.compose import GENERIC_IMAGE, forecaster_service, render
from mrh_services.forecasting.contract import ForecastResponse, ModelInfo, ModelSpec
from mrh_services.forecasting.scheduler import (
    NoModel,
    PostgresStore,
    WindowPlan,
    due,
    forecaster_url,
    incomplete_reason,
    last_complete_step_end,
    plan_window,
    run_project,
    window_query,
)
from mrh_services.projects.manifest import Project, load_projects

from .conftest import REPO_PROJECTS

NOW = datetime(2026, 12, 8, 12, 7, 30, tzinfo=UTC)
STEP = timedelta(minutes=5)
END = datetime(2026, 12, 8, 12, 5, tzinfo=UTC)  # end of the last complete 5-minute step at NOW
SPEC = ModelSpec(inputs=["CO2", "TEM"], window=3, horizon=2, frequency_minutes=5)


def make_project(**forecaster):
    spec = {"targets": ["co2"], **forecaster}
    return Project(id="aq", title="x", measurements={"CO2": "co2", "TEM": "tem"}, forecaster=spec)


def info_with(spec=SPEC):
    return lambda url, station, target: ModelInfo(model=f"aq-{target}-{station}", alias="champion", version="3",
                                                  spec=spec)  # fmt: skip


class FakeStore:
    def __init__(self, windows):
        self.windows = windows  # station -> (times, {column: values})
        self.calls = []
        self.saved = []
        self.models = []
        self.record_fails = False

    def stations(self, project, since):
        return list(self.windows)

    def window(self, project, station, columns, step, start, end):
        self.calls.append((station, columns, step, start, end))
        times, values = self.windows[station]
        return times, {c: values[c] for c in columns}

    def save(self, project, station, target, issued_at, window_end, step, response):
        self.saved.append((station, target, issued_at, window_end, step, response.values))

    def record_model(self, project, station, target, info, seen):
        if self.record_fails:
            raise RuntimeError("permission denied for table models")
        self.models.append((station, target, info.model, info.version, seen))


def full_window():
    times = [END - STEP * 3, END - STEP * 2, END - STEP]
    return times, {"co2": [400.0, 410.0, 420.0], "tem": [20.0, 20.0, 20.0]}


def ok_post(url, request):
    return ForecastResponse(model="m", version="3", values=[1.0, 2.0])


def test_run_project_forecasts_and_saves():
    store = FakeStore({"PGB": full_window()})
    calls = []

    def post(url, request):
        calls.append((url, request))
        return ForecastResponse(model="aq-co2-PGB", version="3", values=[421.0, 422.0])

    result = run_project(make_project(), store, post, info_with(), NOW)
    assert result.forecast == ["PGB/co2"]
    assert store.calls == [("PGB", ["co2", "tem"], STEP, END - STEP * 3, END)]
    url, request = calls[0]
    assert url == "http://forecaster-aq:8000"
    assert request.inputs == {"CO2": [400.0, 410.0, 420.0], "TEM": [20.0, 20.0, 20.0]}  # payload keys
    assert (request.horizon, request.times[-1]) == (2, END - STEP)
    station, target, issued_at, window_end, step, values = store.saved[0]
    assert (station, target) == ("PGB", "co2")
    assert issued_at == NOW.replace(second=0)
    assert (window_end, step, values) == (END - STEP, STEP, [421.0, 422.0])
    assert store.models == [("PGB", "co2", "aq-co2-PGB", "3", NOW.replace(second=0))]


def test_model_record_failure_does_not_stop_forecasts():
    store = FakeStore({"PGB": full_window()})
    store.record_fails = True
    assert run_project(make_project(), store, ok_post, info_with(), NOW).forecast == ["PGB/co2"]


def test_skips_and_failures_per_station():
    times, values = full_window()
    stale = [t - STEP for t in times], values
    gap = [times[0], times[2]], {"co2": [1.0, 2.0], "tem": [1.0, 2.0]}
    invalid = times, {"co2": [1.0, None, 2.0], "tem": [1.0, 1.0, 1.0]}
    store = FakeStore({"STALE": stale, "GAP": gap, "INVALID": invalid, "NOMODEL": full_window(),
                       "BAD": full_window(), "OK": full_window()})  # fmt: skip
    model_info = info_with()

    def info(url, station, target):
        if station == "NOMODEL":
            raise NoModel("aq-co2-NOMODEL@champion")
        return model_info(url, station, target)

    def post(url, request):
        if request.station == "BAD":
            raise RuntimeError("forecaster answered 500")
        return ok_post(url, request)

    result = run_project(make_project(), store, post, info, NOW)
    assert result.skipped == ["STALE/co2", "GAP/co2", "INVALID/co2", "NOMODEL/co2"]
    assert result.failed == ["BAD/co2"]
    assert result.forecast == ["OK/co2"]


def test_wrong_number_of_values_fails():
    store = FakeStore({"PGB": full_window()})
    one_value = ForecastResponse(model="m", version="1", values=[1.0])
    result = run_project(make_project(), store, lambda u, r: one_value, info_with(), NOW)
    assert result.failed == ["PGB/co2"] and store.saved == []


def test_run_project_needs_forecaster():
    with pytest.raises(ValueError, match="no forecaster"):
        run_project(Project(id="aq", title="x", measurements={"A": "a"}), FakeStore({}), None, None, NOW)


def test_plan_from_spec_and_fallback():
    info = ModelInfo(model="m", alias="champion", version="1", spec=SPEC)
    assert plan_window(make_project(), info) == WindowPlan(["CO2", "TEM"], ["co2", "tem"], 3, 2, STEP)

    no_spec = ModelInfo(model="m", alias="champion", version="1")
    fallback = make_project(inputs=["tem"], window=4, horizon=6, frequency_minutes=10)
    assert plan_window(fallback, no_spec) == WindowPlan(["TEM"], ["tem"], 4, 6, timedelta(minutes=10))
    assert plan_window(make_project(window=1, horizon=1, frequency_minutes=1), no_spec).keys == ["CO2", "TEM"]

    spec_without_freq = ModelInfo(model="m", alias="champion", version="1", spec=SPEC.model_copy(
        update={"frequency_minutes": None}))  # fmt: skip
    assert plan_window(make_project(frequency_minutes=15), spec_without_freq).step == timedelta(minutes=15)


def test_plan_errors():
    no_spec = ModelInfo(model="m", alias="champion", version="1")
    with pytest.raises(ValueError, match="window, horizon, frequency_minutes"):
        plan_window(make_project(), no_spec)
    unknown = ModelInfo(model="m", alias="champion", version="1", spec=SPEC.model_copy(update={"inputs": ["PM25"]}))
    with pytest.raises(ValueError, match="unknown measurement"):
        plan_window(make_project(), unknown)


def test_last_complete_step_end():
    assert last_complete_step_end(NOW, STEP) == END
    assert last_complete_step_end(END, STEP) == END
    assert last_complete_step_end(NOW, timedelta(minutes=15)) == datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def test_incomplete_reason():
    times, values = full_window()
    assert incomplete_reason(times, values, times) == ""
    assert incomplete_reason(times[1:], values, times).startswith("1 of 3 steps missing")
    assert "co2" in incomplete_reason(times, {"co2": [1.0, None, 1.0]}, times)


def test_due():
    project = make_project(interval_minutes=15)
    assert due(project, NOW, None)
    assert not due(project, NOW, datetime(2026, 12, 8, 12, 0, 10, tzinfo=UTC))  # already ran in this interval
    assert due(project, NOW, datetime(2026, 12, 8, 11, 59, tzinfo=UTC))
    assert not due(Project(id="aq", title="x", measurements={"A": "a"}), NOW, None)


def test_window_query():
    text = window_query(make_project(), ["co2"]).as_string()
    assert 'avg("co2") FROM "aq".valid_measurements' in text
    assert "time >= %s AND time < %s GROUP BY step ORDER BY step" in text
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
    t1, t2 = END - STEP * 2, END - STEP
    rows = [(t1, 410.0, 19.0), (t2, 420.0, 20.0)]
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: FakeConn(log, rows))
    store = PostgresStore("postgresql://test")
    project = make_project()
    times, inputs = store.window(project, "PGB", ["co2", "tem"], STEP, t1, END)
    assert times == [t1, t2]
    assert inputs == {"co2": [410.0, 420.0], "tem": [19.0, 20.0]}
    assert log[-1][2] == (STEP, "PGB", t1, END)
    assert store.stations(project, NOW) == [t1, t2]  # first column of each row
    store.save(project, "PGB", "co2", NOW, t2, STEP, ForecastResponse(model="m", version="1", values=[1.0, 2.0]))
    kind, query, saved = log[-1]
    assert kind == "many" and 'INSERT INTO "aq".forecasts' in query
    assert saved == [(NOW, "PGB", "co2", 1, t2, t2 + STEP, 1.0, "m", "1"),
                     (NOW, "PGB", "co2", 2, t2, t2 + 2 * STEP, 2.0, "m", "1")]  # fmt: skip
    store.record_model(project, "PGB", "co2", ModelInfo(model="m", alias="champion", version="3",
                                                       tags={"promotion_mae_ppm": "59.2"}), NOW)  # fmt: skip
    kind, query, params = log[-1]
    assert 'INSERT INTO "aq".models' in query and "DO UPDATE SET tags = EXCLUDED.tags" in query
    assert params[:4] == ("PGB", "co2", "m", "3") and params[4].obj == {"promotion_mae_ppm": "59.2"}


def test_compose_service_generic_and_project_image():
    generic = forecaster_service(make_project(memory_mb=512))
    assert generic["image"] == GENERIC_IMAGE
    assert generic["build"] == {"context": ".", "target": "forecaster"}
    assert generic["mem_limit"] == "512m"
    assert generic["environment"]["MODEL_TEMPLATE"] == "{project}-{target}-{station}"
    assert (generic["environment"]["MODEL_INPUT"], generic["environment"]["MODEL_OUTPUT_FIELD"]) == ("frame", "")
    records = forecaster_service(make_project(model_input="records", output_field="co2_ppm"))
    assert records["environment"]["MODEL_OUTPUT_FIELD"] == "co2_ppm"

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
