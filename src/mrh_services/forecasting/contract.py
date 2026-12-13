"""HTTP contract between the platform scheduler and a project's forecaster container.

`POST /forecast` with a `ForecastRequest` returns a `ForecastResponse`; `GET /health` returns 200 when the server
runs; `GET /model-info?station=..&target=..` returns a `ModelInfo`. A project image that wants its own server
only has to honour these three endpoints on port 8000. The generic server is `mrh_services.forecasting.server`.

The model gets a pandas DataFrame: one row per step (index: step start times, oldest first), one column per
input, and must return `horizon` numbers (any array-like) for the requested target.
"""

import math
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

FORECASTER_PORT = 8000
STATION_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
COLUMN_PATTERN = r"^[a-z][a-z0-9_]{0,62}$"


class ForecastRequest(BaseModel):
    """The last `len(times)` steps of one station, oldest first."""

    model_config = ConfigDict(extra="forbid")

    station: str = Field(pattern=STATION_PATTERN)
    target: str = Field(pattern=COLUMN_PATTERN)
    horizon: int = Field(ge=1, le=1000)
    times: list[datetime] = Field(min_length=1, max_length=10000)
    inputs: dict[str, list[float]] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def _consistent(self) -> "ForecastRequest":
        for name, values in self.inputs.items():
            if len(values) != len(self.times):
                raise ValueError(f"input '{name}' has {len(values)} values for {len(self.times)} times")
            if not all(math.isfinite(v) for v in values):
                raise ValueError(f"input '{name}' contains non-finite values")
        return self


class ForecastResponse(BaseModel):
    """`horizon` forecast values, one per step after the last input time."""

    model: str
    version: str
    values: list[float] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def _finite(self) -> "ForecastResponse":
        if not all(math.isfinite(v) for v in self.values):
            raise ValueError("forecast contains non-finite values")
        return self


class ModelInfo(BaseModel):
    """The model version an alias points to."""

    model: str
    alias: str
    version: str
