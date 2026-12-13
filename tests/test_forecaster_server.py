"""Tests of the generic forecaster: model cache, forecast logic and the HTTP endpoints (fake registry)."""

import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from mrh_services.forecasting.contract import ForecastRequest, ForecastResponse
from mrh_services.forecasting.server import Forecaster, ModelCache, ModelNotFound, serve

T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


class LastPlusStep:
    """Returns last co2 + 1, + 2, ... like the smoke test's model."""

    def __init__(self, horizon=3, kind="list"):
        self.horizon = horizon
        self.kind = kind
        self.frames = []

    def predict(self, frame):
        self.frames.append(frame)
        values = [frame["co2"].iloc[-1] + step for step in range(1, self.horizon + 1)]
        if self.kind == "array":
            return np.array(values).reshape(-1, 1)
        if self.kind == "frame":
            return pd.DataFrame({"yhat": values})
        return values


class FakeRegistry:
    def __init__(self, versions):
        self.versions = versions  # name -> current version
        self.loads = []
        self.lookups = 0
        self.models = {}

    def version_for_alias(self, name, alias):
        self.lookups += 1
        if name not in self.versions:
            raise ModelNotFound(f"{name}@{alias}")
        return self.versions[name]

    def load(self, name, version):
        self.loads.append((name, version))
        return self.models.get((name, version), LastPlusStep())


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def request(horizon=3, **change):
    data = {
        "station": "PGB",
        "target": "co2",
        "horizon": horizon,
        "times": [T0 + timedelta(minutes=5 * i) for i in range(3)],
        "inputs": {"co2": [400.0, 410.0, 420.0], "tem": [20.0, 20.5, 21.0]},
    }
    return ForecastRequest.model_validate({**data, **change})


def test_cache_reuses_model_until_ttl_then_follows_alias():
    registry = FakeRegistry({"aq-co2-PGB": "1"})
    clock = Clock()
    cache = ModelCache(registry, ttl=60, clock=clock)
    _, v1 = cache.get("aq-co2-PGB", "champion")
    clock.now = 30
    cache.get("aq-co2-PGB", "champion")
    assert (registry.lookups, registry.loads) == (1, [("aq-co2-PGB", "1")])

    clock.now = 61  # alias unchanged: looked up again, not reloaded
    cache.get("aq-co2-PGB", "champion")
    assert registry.lookups == 2 and len(registry.loads) == 1

    registry.versions["aq-co2-PGB"] = "2"  # promotion
    clock.now = 200
    _, v2 = cache.get("aq-co2-PGB", "champion")
    assert (v1, v2) == ("1", "2")
    assert registry.loads[-1] == ("aq-co2-PGB", "2")


@pytest.mark.parametrize("kind", ["list", "array", "frame"])
def test_forecast_accepts_common_model_outputs(kind):
    registry = FakeRegistry({"aq-co2-PGB": "7"})
    model = LastPlusStep(kind=kind)
    registry.models[("aq-co2-PGB", "7")] = model
    forecaster = Forecaster("aq", "{project}-{target}-{station}", "champion", ModelCache(registry))
    response = forecaster.forecast(request())
    assert response == ForecastResponse(model="aq-co2-PGB", version="7", values=[421.0, 422.0, 423.0])
    frame = model.frames[0]
    assert list(frame.columns) == ["co2", "tem"]
    assert frame.index[0] == pd.Timestamp(T0)


def test_forecast_rejects_wrong_length():
    registry = FakeRegistry({"aq-co2-PGB": "1"})
    forecaster = Forecaster("aq", "{project}-{target}-{station}", "champion", ModelCache(registry))
    with pytest.raises(ValueError, match="expected 5"):
        forecaster.forecast(request(horizon=5))


def test_info():
    forecaster = Forecaster("aq", "{station}", "champion", ModelCache(FakeRegistry({"PGB": "3"})))
    assert forecaster.info("co2", "PGB").version == "3"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"inputs": {"co2": [1.0]}}, "1 values for 3 times"),
        ({"inputs": {"co2": [1.0, float("nan"), 2.0]}}, "non-finite"),
        ({"station": "a/b"}, "pattern"),
    ],
)
def test_invalid_requests(change, message):
    with pytest.raises(ValueError, match=message):
        request(**change)


def test_response_must_be_finite():
    with pytest.raises(ValueError, match="non-finite"):
        ForecastResponse(model="m", version="1", values=[float("inf")])


class Broken:
    def predict(self, frame):
        raise RuntimeError("model exploded")


@pytest.fixture
def server():
    registry = FakeRegistry({"aq-co2-PGB": "1", "aq-co2-BAD": "1"})
    registry.models[("aq-co2-BAD", "1")] = Broken()
    forecaster = Forecaster("aq", "{project}-{target}-{station}", "champion", ModelCache(registry))
    httpd = serve(forecaster, host="127.0.0.1", port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def call(url, body=None):
    data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    req = urllib.request.Request(url, data=data, method="GET" if data is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_http_health_and_forecast(server):
    assert call(f"{server}/health") == (200, {"status": "ok", "project": "aq"})
    status, body = call(f"{server}/forecast", json.loads(request().model_dump_json()))
    assert status == 200
    assert body["values"] == [421.0, 422.0, 423.0]


def test_http_model_info(server):
    status, body = call(f"{server}/model-info?station=PGB&target=co2")
    assert (status, body["model"], body["version"]) == (200, "aq-co2-PGB", "1")


def test_http_errors(server):
    unknown = json.loads(request(station="NOPE").model_dump_json())
    assert call(f"{server}/forecast", unknown)[0] == 404
    assert call(f"{server}/forecast", b"not json")[0] == 400
    assert call(f"{server}/model-info?station=PGB")[0] == 400
    broken = json.loads(request(station="BAD").model_dump_json())
    status, body = call(f"{server}/forecast", broken)
    assert status == 500 and "model exploded" in body["error"]
    assert call(f"{server}/nope")[0] == 404
    assert call(f"{server}/nope", {"a": 1})[0] == 404
