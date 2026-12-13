"""Generic forecaster server: serves any MLflow pyfunc model per station at an alias (default `champion`).

Runs in the forecaster image (`mrh-services-forecaster`, extra `forecaster`), or in a project image built
`FROM` it with the project's own packages added. Settings come from the environment (set by the generated
`compose.projects.yaml`): `FORECASTER_PROJECT`, `MODEL_TEMPLATE`, `MODEL_ALIAS`, `MLFLOW_TRACKING_URI`.

Promotion needs no redeploy: the alias is re-resolved at most every `ALIAS_TTL_SECONDS`, and a new version is
loaded (by version number, so a request never mixes two versions) when the alias moves.
"""

import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from typing import Any, Protocol
from urllib.parse import parse_qs, urlparse

from pydantic import ValidationError

from mrh_services.forecasting.contract import (
    FORECASTER_PORT,
    ForecastRequest,
    ForecastResponse,
    ModelInfo,
)

log = logging.getLogger(__name__)

ALIAS_TTL_SECONDS = 60.0
MAX_BODY_BYTES = 2 * 1024 * 1024


class ModelNotFound(LookupError):
    """The registered model or its alias does not exist."""


class Registry(Protocol):
    def version_for_alias(self, name: str, alias: str) -> str: ...

    def load(self, name: str, version: str) -> Any: ...


@dataclass
class _Entry:
    version: str
    model: Any
    checked: float


class ModelCache:
    """Loaded models by name; re-resolves the alias after `ttl` seconds and reloads when it moved."""

    def __init__(self, registry: Registry, ttl: float = ALIAS_TTL_SECONDS, clock: Callable[[], float] = time.monotonic):
        self._registry = registry
        self._ttl = ttl
        self._clock = clock
        self._entries: dict[str, _Entry] = {}
        self._lock = Lock()

    def get(self, name: str, alias: str) -> tuple[Any, str]:
        """Return (model, version) for `name@alias`."""
        with self._lock:
            now = self._clock()
            entry = self._entries.get(name)
            if entry is not None and now - entry.checked < self._ttl:
                return entry.model, entry.version
            version = self._registry.version_for_alias(name, alias)
            if entry is None or entry.version != version:
                log.info("loading %s version %s (%s)", name, version, alias)
                entry = _Entry(version, self._registry.load(name, version), now)
                self._entries[name] = entry
            else:
                entry.checked = now
            return entry.model, entry.version


class Forecaster:
    """Turns a request into a forecast with the station's model; independent of HTTP and MLflow."""

    def __init__(self, project: str, model_template: str, alias: str, cache: ModelCache) -> None:
        self.project = project
        self.model_template = model_template
        self.alias = alias
        self.cache = cache

    def model_name(self, target: str, station: str) -> str:
        return self.model_template.format(project=self.project, target=target, station=station)

    def info(self, target: str, station: str) -> ModelInfo:
        name = self.model_name(target, station)
        _, version = self.cache.get(name, self.alias)
        return ModelInfo(model=name, alias=self.alias, version=version)

    def forecast(self, request: ForecastRequest) -> ForecastResponse:
        import pandas as pd

        name = self.model_name(request.target, request.station)
        model, version = self.cache.get(name, self.alias)
        frame = pd.DataFrame(request.inputs, index=pd.DatetimeIndex(request.times, name="time"))
        raw = model.predict(frame)
        values = [float(v) for v in pd.Series(_flatten(raw)).tolist()]
        if len(values) != request.horizon:
            raise ValueError(f"model {name} v{version} returned {len(values)} values, expected {request.horizon}")
        return ForecastResponse(model=name, version=version, values=values)


def _flatten(raw: Any) -> list[Any]:
    """Model output (list, numpy array, Series or one-column DataFrame) as a flat list."""
    if hasattr(raw, "to_numpy"):
        raw = raw.to_numpy()
    if hasattr(raw, "ravel"):
        raw = raw.ravel().tolist()
    return list(raw)


class MlflowRegistry:  # pragma: no cover - needs an MLflow server (covered by the smoke test)
    """Registry backed by the platform MLflow (`MLFLOW_TRACKING_URI`, internal `http://mlflow:5000`)."""

    def __init__(self) -> None:
        from mlflow import MlflowClient

        self._client = MlflowClient()

    def version_for_alias(self, name: str, alias: str) -> str:
        from mlflow.exceptions import MlflowException

        try:
            return str(self._client.get_model_version_by_alias(name, alias).version)
        except MlflowException as error:
            raise ModelNotFound(f"{name}@{alias}: {error.message}") from error

    def load(self, name: str, version: str) -> Any:
        import mlflow.pyfunc

        return mlflow.pyfunc.load_model(f"models:/{name}/{version}")


def make_handler(forecaster: Forecaster) -> type[BaseHTTPRequestHandler]:
    """HTTP handler for the contract's three endpoints."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "mrh-forecaster"

        def log_message(self, format: str, *args: Any) -> None:
            log.debug("%s %s", self.address_string(), format % args)

        def _send(self, status: HTTPStatus, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _guard(self, action: Callable[[], dict[str, Any]]) -> None:
            try:
                self._send(HTTPStatus.OK, action())
            except ModelNotFound as error:
                self._send(HTTPStatus.NOT_FOUND, {"error": str(error)})
            except (ValidationError, ValueError, KeyError) as error:
                self._send(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            except Exception as error:  # boundary: any model failure becomes an HTTP 500 with its message
                log.exception("forecast failed")
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(error).__name__}: {error}"})

        def do_GET(self) -> None:
            url = urlparse(self.path)
            if url.path == "/health":
                self._send(HTTPStatus.OK, {"status": "ok", "project": forecaster.project})
            elif url.path == "/model-info":
                query = parse_qs(url.query)
                self._guard(lambda: forecaster.info(query["target"][0], query["station"][0]).model_dump())
            else:
                self._send(HTTPStatus.NOT_FOUND, {"error": f"unknown path {url.path}"})

        def do_POST(self) -> None:
            if urlparse(self.path).path != "/forecast":
                self._send(HTTPStatus.NOT_FOUND, {"error": f"unknown path {self.path}"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                self._send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "request too large"})
                return
            body = self.rfile.read(length)
            self._guard(lambda: forecaster.forecast(ForecastRequest.model_validate_json(body)).model_dump())

    return Handler


def serve(forecaster: Forecaster, host: str = "0.0.0.0", port: int = FORECASTER_PORT) -> ThreadingHTTPServer:
    """Create the HTTP server (call `serve_forever()` on it)."""
    return ThreadingHTTPServer((host, port), make_handler(forecaster))


def main() -> None:  # pragma: no cover - started in the forecaster container
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    forecaster = Forecaster(
        project=os.environ["FORECASTER_PROJECT"],
        model_template=os.environ["MODEL_TEMPLATE"],
        alias=os.environ.get("MODEL_ALIAS", "champion"),
        cache=ModelCache(MlflowRegistry()),
    )
    server = serve(forecaster)
    log.info("forecaster for %s on port %s", forecaster.project, FORECASTER_PORT)
    server.serve_forever()
