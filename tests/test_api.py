"""Tests of the forecast API (fake store, no database), its keys and its rate limit."""

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient

from mrh_services.api.app import KeyCache, create_app
from mrh_services.api.keys import (
    KEY_PREFIX,
    ApiKey,
    check_name,
    create_key,
    generate_key,
    hash_key,
    list_keys,
    revoke_key,
)
from mrh_services.api.ratelimit import RateLimiter
from mrh_services.api.store import ForecastRow, ModelRow, PostgresApiStore, latest_forecasts_query, models_query
from mrh_services.projects.manifest import Project

T0 = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
STEP = timedelta(minutes=15)
AQ = Project(
    id="aq",
    title="Air quality",
    measurements={"CO2": {"column": "co2", "unit": "ppm"}, "TEM": "tem"},
    forecaster={"targets": ["co2"], "model_input": "records", "output_field": "co2_ppm"},
)
NOISE = Project(id="noise", title="Noise", measurements={"LAEQ": "laeq"})
ALL_KEY, AQ_KEY = "mrh_all", "mrh_aq"


def rows(station, version="3"):
    return [ForecastRow(station, T0, T0 - STEP, f"aq-co2-{station}", version, h, T0 - STEP + h * STEP, 600.0 + h)
            for h in (1, 2)]  # fmt: skip


class FakeStore:
    def __init__(self):
        self.keys = {hash_key(ALL_KEY): ApiKey("all", None), hash_key(AQ_KEY): ApiKey("aq-only", ("aq",))}
        self.key_lookups = 0
        self.calls = []

    def key(self, key_hash):
        self.key_lookups += 1
        return self.keys.get(key_hash)

    def stations(self, project):
        return {"PGB": (T0, T0), "UTEC": (T0 - STEP, None)}

    def models(self, project, history):
        current = ModelRow("PGB", "co2", "aq-co2-PGB", "3", {"promotion_mae_ppm": "59.184"}, T0, T0)
        return [current, ModelRow("PGB", "co2", "aq-co2-PGB", "2", {}, T0 - STEP, T0 - STEP)] if history else [current]

    def latest_forecasts(self, project, target, station):
        self.calls.append((project.id, target, station))
        data = {"PGB": rows("PGB"), "UTEC": rows("UTEC", "5")}
        if station is None:
            return data["PGB"] + data["UTEC"]
        return data.get(station, [])


@pytest.fixture
def store():
    return FakeStore()


def client(store, per_minute=100):
    return TestClient(create_app({"aq": AQ, "noise": NOISE}, store, RateLimiter(per_minute)))


def get(c, path, key=ALL_KEY):
    return c.get(path, headers={"X-API-Key": key} if key else {})


def test_health_needs_no_key(store):
    assert client(store).get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize("key", [None, "mrh_wrong"])
def test_v1_needs_a_valid_key(store, key):
    response = get(client(store), "/v1/projects", key)
    assert response.status_code == 401
    assert "X-API-Key" in response.json()["detail"]


def test_projects_follow_key_scope(store):
    c = client(store)
    assert [p["id"] for p in get(c, "/v1/projects").json()] == ["aq", "noise"]
    assert get(c, "/v1/projects", AQ_KEY).json() == [{"id": "aq", "title": "Air quality", "targets": ["co2"]}]
    assert get(c, "/v1/noise/stations", AQ_KEY).status_code == 403
    assert get(c, "/v1/nope/stations").status_code == 404
    assert get(c, "/v1/Bad-Id/stations").status_code == 422


def test_stations(store):
    body = get(client(store), "/v1/aq/stations").json()
    t0 = "2026-12-14T10:00:00Z"
    assert body[0] == {"station": "PGB", "last_measurement": t0, "last_forecast": t0}
    assert body[1]["last_forecast"] is None


def test_forecast_all_stations(store):
    body = get(client(store), "/v1/aq/forecast", AQ_KEY).json()
    assert (body["project"], body["target"], body["unit"]) == ("aq", "co2", "ppm")
    assert [f["station"] for f in body["forecasts"]] == ["PGB", "UTEC"]
    pgb = body["forecasts"][0]
    assert (pgb["model"], pgb["version"], pgb["window_end"]) == ("aq-co2-PGB", "3", "2026-12-14T09:45:00Z")
    assert pgb["steps"] == [
        {"horizon": 1, "time": "2026-12-14T10:00:00Z", "value": 601.0},
        {"horizon": 2, "time": "2026-12-14T10:15:00Z", "value": 602.0},
    ]
    assert store.calls == [("aq", "co2", None)]


def test_forecast_one_station_and_target(store):
    c = client(store)
    body = get(c, "/v1/aq/forecast?station=UTEC&target=co2").json()
    assert [f["version"] for f in body["forecasts"]] == ["5"]
    assert get(c, "/v1/aq/forecast?station=NONE").status_code == 404
    assert get(c, "/v1/aq/forecast?target=tem").status_code == 404  # measured, not forecast
    assert get(c, "/v1/aq/forecast?station=a%2Fb").status_code == 422
    assert get(c, "/v1/noise/forecast").status_code == 404  # no forecaster


def test_models(store):
    c = client(store)
    [current] = get(c, "/v1/aq/models").json()
    assert (current["version"], current["tags"]) == ("3", {"promotion_mae_ppm": "59.184"})
    assert [m["version"] for m in get(c, "/v1/aq/models?history=true").json()] == ["3", "2"]
    assert get(c, "/v1/noise/models", AQ_KEY).status_code == 403


def test_models_query():
    assert "DISTINCT ON (station, target)" in models_query(AQ, False).as_string()
    assert "DISTINCT" not in models_query(AQ, True).as_string()


def test_rate_limit_per_key(store):
    c = client(store, per_minute=2)
    assert [get(c, "/v1/projects").status_code for _ in range(3)] == [200, 200, 429]
    refused = get(c, "/v1/projects")
    assert int(refused.headers["Retry-After"]) >= 1
    assert get(c, "/v1/projects", AQ_KEY).status_code == 200  # other key, own bucket


def test_failed_keys_are_rate_limited(store):
    c = client(store, per_minute=2)
    assert [get(c, "/v1/projects", "mrh_wrong").status_code for _ in range(3)] == [401, 401, 429]


def test_internal_errors_hide_details(store):
    def broken(project):
        raise RuntimeError("database password is hunter2")

    store.stations = broken
    response = TestClient(create_app({"aq": AQ}, store, RateLimiter(100)), raise_server_exceptions=False).get(
        "/v1/aq/stations", headers={"X-API-Key": ALL_KEY}
    )
    assert response.status_code == 500
    assert response.json() == {"detail": "internal error"}


def test_key_cache(store):
    now = [0.0]
    cache = KeyCache(store, ttl=60, clock=lambda: now[0])
    assert cache.get(ALL_KEY).name == "all"
    assert cache.get("mrh_wrong") is None
    cache.get(ALL_KEY)
    cache.get("mrh_wrong")
    assert store.key_lookups == 2  # hits and misses cached
    now[0] = 61
    del store.keys[hash_key(ALL_KEY)]  # revoked
    assert cache.get(ALL_KEY) is None


def test_rate_limiter_refills():
    now = [0.0]
    limiter = RateLimiter(60, clock=lambda: now[0], max_clients=2)
    assert all(limiter.allow("a")[0] for _ in range(60))
    assert limiter.allow("a") == (False, 1)
    now[0] = 1.0
    assert limiter.allow("a") == (True, 0)
    limiter.allow("b")
    now[0] = 1000.0
    assert limiter.allow("c") == (True, 0)  # full buckets of idle clients were dropped
    with pytest.raises(ValueError, match="at least 1"):
        RateLimiter(0)


def test_generate_and_hash_keys():
    key = generate_key()
    assert key.startswith(KEY_PREFIX) and len(key) == len(KEY_PREFIX) + 43
    assert generate_key() != key
    assert hash_key("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert check_name("partner.one") == "partner.one"
    with pytest.raises(ValueError, match="letters"):
        check_name("bad name")
    assert ApiKey("x", None).allows("aq") and not ApiKey("x", ("noise",)).allows("aq")


class FakeConn:
    """Records statements; rows to return per call."""

    def __init__(self, results=(), rowcount=1, fail=None):
        self.statements = []
        self.results = list(results)
        self.rowcount = rowcount
        self.fail = fail

    def execute(self, query, params=None):
        text = query.as_string() if hasattr(query, "as_string") else query
        self.statements.append((text, params))
        if self.fail:
            raise self.fail
        return self

    def fetchall(self):
        return self.results.pop(0)

    def fetchone(self):
        result = self.results.pop(0)
        return result[0] if result else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_create_list_revoke_keys():
    conn = FakeConn()
    key = create_key(conn, "partner", ["aq"])
    text, params = conn.statements[0]
    assert "INSERT INTO platform.api_keys" in text
    assert params == ("partner", hash_key(key), ["aq"])  # only the hash is stored

    with pytest.raises(ValueError, match="exists already"):
        create_key(FakeConn(fail=psycopg.errors.UniqueViolation()), "partner", None)

    listed = list_keys(FakeConn([[("a", None, T0, None), ("b", ["aq"], T0, T0)]]))
    assert [(r.name, r.projects, r.revoked_at) for r in listed] == [("a", None, None), ("b", ("aq",), T0)]

    assert revoke_key(FakeConn(rowcount=1), "a") is True
    assert revoke_key(FakeConn(rowcount=0), "a") is False


def test_postgres_store(monkeypatch):
    results = [
        [("all", None)],  # key
        [],  # unknown key
        [("PGB", T0), ("UTEC", T0)],  # measured
        [("PGB", T0), ("OLD", T0)],  # forecast
        [tuple(vars(r).values()) for r in rows("PGB")],
        [("PGB", "co2", "aq-co2-PGB", "3", {}, T0, T0)],
    ]
    conn = FakeConn(results)
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: conn)
    store = PostgresApiStore("postgresql://test")
    assert store.key("hash") == ApiKey("all", None)
    assert store.key("other") is None
    assert store.stations(AQ) == {"OLD": (None, T0), "PGB": (T0, T0), "UTEC": (T0, None)}
    assert store.latest_forecasts(AQ, "co2", "PGB") == rows("PGB")
    assert conn.statements[-1][1] == ("co2", "PGB", "PGB", "co2")
    assert store.models(AQ, False) == [ModelRow("PGB", "co2", "aq-co2-PGB", "3", {}, T0, T0)]


def test_latest_forecasts_query():
    text = latest_forecasts_query(AQ).as_string()
    assert 'FROM "aq".forecasts f JOIN latest USING (station, issued_at)' in text
    assert "ORDER BY f.station, f.horizon" in text
