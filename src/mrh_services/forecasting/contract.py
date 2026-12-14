"""HTTP contract between the platform scheduler and a project's forecaster container.

- `GET /health` returns 200 when the server runs.
- `GET /model-info?station=..&target=..` returns a `ModelInfo`: the version the alias points to and, when the
  model carries it, its `ModelSpec` (window settings from the MLflow metadata `forecaster_spec`).
- `POST /forecast` with a `ForecastRequest` returns a `ForecastResponse`.

A project image that wants its own server only has to honour these three endpoints on port 8000. The generic
server is `mrh_services.forecasting.server`. Measurement names are the **payload keys** of the manifest (e.g.
`TEM`, `CO2`), as the models were trained on them; the database columns may differ (e.g. `tem`, `co2`).
"""

import math
from datetime import datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field, model_validator

FORECASTER_PORT = 8000
STATION_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
COLUMN_PATTERN = r"^[a-z][a-z0-9_]{0,62}$"
SPEC_METADATA_KEY = "forecaster_spec"
# Model version tags passed on to the platform (lineage and promotion record, e.g. from aq_forecasting's
# `publish` and `promote` steps); other tags stay in MLflow.
SHARED_TAG_PREFIXES = ("promotion_", "promoted_", "source_")
SHARED_TAGS = {"published_at", "git_commit", "package_version", "model_type", "data_start", "data_end"}
# The workstation's MLflow address: meaningless on the platform, and it may name a local host or path.
PRIVATE_TAGS = {"source_tracking_uri"}
MAX_TAG_LENGTH = 2000


def shared_tags(tags: dict[str, str]) -> dict[str, str]:
    """The model version tags the platform keeps (see `SHARED_TAGS`), values cut to `MAX_TAG_LENGTH`."""
    return {
        name: str(value)[:MAX_TAG_LENGTH]
        for name, value in sorted(tags.items())
        if (name in SHARED_TAGS or name.startswith(SHARED_TAG_PREFIXES)) and name not in PRIVATE_TAGS
    }


class ModelSpec(BaseModel):
    """The data a model expects, from its MLflow metadata `forecaster_spec`.

    Attributes:
        inputs: payload keys of the input measurements, in training order (`features`).
        window: input steps (`input_sequence_length`).
        horizon: forecast steps (`output_sequence_length`).
        frequency_minutes: step size (`freq`, e.g. `15min`); `None` when the model does not say.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    inputs: list[str] = Field(min_length=1, max_length=50)
    window: int = Field(ge=1, le=10000)
    horizon: int = Field(ge=1, le=1000)
    frequency_minutes: int | None = Field(default=None, ge=1, le=1440)

    @classmethod
    def from_metadata(cls, spec: dict) -> "ModelSpec":
        """Read a `forecaster_spec` mapping (`features`, `input_sequence_length`, `output_sequence_length`,
        `freq` as a pandas offset such as `15min`)."""
        freq = spec.get("freq")
        minutes = None
        if freq:
            import pandas as pd

            step = pd.Timedelta(pd.tseries.frequencies.to_offset(freq))
            if step < pd.Timedelta(minutes=1) or step % pd.Timedelta(minutes=1):
                raise ValueError(f"freq '{freq}' must be a whole number of minutes")
            minutes = int(step / timedelta(minutes=1))
        return cls(
            inputs=spec["features"],
            window=spec["input_sequence_length"],
            horizon=spec["output_sequence_length"],
            frequency_minutes=minutes,
        )


class ForecastRequest(BaseModel):
    """The last `len(times)` steps of one station, oldest first, without gaps."""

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
    """The model version an alias points to, its window settings when the model carries them, and its shared
    tags (lineage and promotion record)."""

    model: str
    alias: str
    version: str
    spec: ModelSpec | None = None
    tags: dict[str, str] = Field(default_factory=dict)
