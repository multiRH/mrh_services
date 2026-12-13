"""Load and validate project manifests.

A project joins the platform with one folder, `projects/<id>/`, holding `project.yaml` (this model) and
optionally Grafana dashboards (`*.json`). The project id becomes the database schema, the MQTT topic prefix and
the Grafana folder, so it is restricted to safe identifiers.
"""

import re
import string
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

MANIFEST_NAME = "project.yaml"
PROJECT_ID_PATTERN = r"^[a-z][a-z0-9_]{1,30}$"
COLUMN_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
MAX_MEASUREMENTS = 50
# Schemas that exist in the platform database or belong to Postgres/TimescaleDB.
RESERVED_IDS = {"public", "platform", "mlflow", "information_schema"}
RESERVED_PREFIXES = ("pg_", "timescaledb", "_timescaledb")
# Columns every measurements table has.
RESERVED_COLUMNS = {"time", "station"}


MODEL_PLACEHOLDERS = {"project", "target", "station"}


class ManifestError(ValueError):
    """A manifest is missing, unreadable or invalid."""


class Quantity(BaseModel):
    """One measured quantity: its column, unit and valid range.

    In `project.yaml` a measurement is either the column name (`CO2: co2`) or this mapping
    (`CO2: {column: co2, unit: ppm, min: 0}`). Ingestion stores every reading as sent (raw); values outside
    `[min, max]` read as NULL in the view `<id>.valid_measurements`, which the scheduler and dashboards use.

    Attributes:
        column: column of `<id>.measurements` (double precision).
        unit: physical unit, e.g. `ppm`, `°C`, `%`; shown in the database column comment and the docs.
        min: smallest valid value (inclusive); `None` = no lower bound.
        max: largest valid value (inclusive); `None` = no upper bound.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    column: str
    unit: str | None = Field(default=None, min_length=1, max_length=32)
    min: float | None = None
    max: float | None = None

    @field_validator("column")
    @classmethod
    def _valid_column(cls, value: str) -> str:
        if not COLUMN_PATTERN.match(value):
            raise ValueError(f"column '{value}': lower-case letters, digits and _, starting with a letter")
        if value in RESERVED_COLUMNS:
            raise ValueError(f"column '{value}' is reserved")
        return value

    @model_validator(mode="after")
    def _ordered_range(self) -> "Quantity":
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f"column '{self.column}': min {self.min} is greater than max {self.max}")
        return self


class Forecaster(BaseModel):
    """How the platform forecasts a project (optional section `forecaster:`).

    The forecaster runs in its own container: the project's image (code and dependencies, never the model), or
    the generic platform forecaster image when `image` is omitted. It serves the MLflow model
    `model.format(project=..., target=..., station=...)` at `alias`. Every `interval_minutes` the platform
    scheduler sends it the last window of each station.

    The window settings come from the model itself, from its MLflow metadata `forecaster_spec` (`features`,
    `input_sequence_length`, `output_sequence_length`, `freq`), so a new model version may change them. The
    fields `inputs`, `frequency_minutes`, `window` and `horizon` are used only for models without that metadata.

    Attributes:
        image: image without tag (e.g. `ghcr.io/multirh/aq-forecasting`); `None` = generic forecaster image.
        tag: image tag, required with `image`; bumped by a reviewed pull request.
        model: registered model name template with `{station}` and optionally `{project}`, `{target}`.
        alias: MLflow alias that is served.
        targets: measurements to forecast (column or payload key); they name the models and `forecasts.target`.
        model_input: `records` = a list with one request `{station, measurements: [{timestamp, <key>: value}]}`
            (payload keys, oldest first), answered with a list of one response; `frame` = a pandas DataFrame
            (index: step times, oldest first; columns: payload keys), answered with `horizon` numbers.
        output_field: the response field holding the forecast values (required with `records`, e.g. `co2_ppm`).
        inputs: fallback model inputs (payload keys or columns); `None` = all measurements.
        frequency_minutes: fallback step size; measurements are averaged per step.
        window: fallback number of input steps.
        horizon: fallback number of forecast steps.
        interval_minutes: how often forecasts are issued.
        memory_mb: memory limit of the forecaster container.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    image: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9._/-]{0,199}$")
    tag: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
    model: str = Field(default="{project}-{target}-{station}", min_length=1, max_length=200)
    alias: str = Field(default="champion", pattern=r"^[A-Za-z0-9_-]{1,64}$")
    targets: list[str] = Field(min_length=1, max_length=10)
    model_input: Literal["records", "frame"] = "frame"
    output_field: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
    inputs: list[str] | None = Field(default=None, min_length=1, max_length=50)
    frequency_minutes: int | None = Field(default=None, ge=1, le=1440)
    window: int | None = Field(default=None, ge=1, le=10000)
    horizon: int | None = Field(default=None, ge=1, le=1000)
    interval_minutes: int = Field(default=15, ge=1, le=1440)
    memory_mb: int = Field(default=1024, ge=128, le=4096)

    @field_validator("model")
    @classmethod
    def _valid_model_template(cls, value: str) -> str:
        names = {name for _, name, _, _ in string.Formatter().parse(value) if name is not None}
        if not names <= MODEL_PLACEHOLDERS:
            raise ValueError(f"model: only {{project}}, {{target}} and {{station}} are allowed, got {sorted(names)}")
        if "station" not in names:
            raise ValueError("model must contain {station}: one registered model per station")
        return value

    @model_validator(mode="after")
    def _image_and_tag_together(self) -> "Forecaster":
        if (self.image is None) != (self.tag is None):
            raise ValueError("forecaster: give both image and tag, or neither (generic image)")
        if self.model_input == "records" and self.output_field is None:
            raise ValueError("forecaster: model_input 'records' needs output_field (e.g. co2_ppm)")
        return self


class Project(BaseModel):
    """One project's manifest.

    Attributes:
        id: project id; the folder name, schema name and MQTT topic prefix.
        title: human-readable name.
        timestamp: payload key holding the RFC 3339 time of a reading.
        measurements: payload key -> `Quantity` (column, unit, valid range); a plain string is the column.
        compress_after_days: compress chunks older than this.
        retention_days: drop raw rows older than this; `None` keeps everything.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=PROJECT_ID_PATTERN)
    title: str = Field(min_length=1, max_length=100)
    timestamp: str = Field(default="ts", min_length=1, max_length=64)
    measurements: dict[str, Quantity]
    compress_after_days: int = Field(default=30, ge=1, le=3650)
    retention_days: int | None = Field(default=None, ge=1, le=36500)
    forecaster: Forecaster | None = None

    @field_validator("id")
    @classmethod
    def _not_reserved(cls, value: str) -> str:
        if value in RESERVED_IDS or value.startswith(RESERVED_PREFIXES):
            raise ValueError(f"'{value}' is reserved")
        return value

    @field_validator("measurements", mode="before")
    @classmethod
    def _column_shorthand(cls, value: object) -> object:
        if isinstance(value, dict):
            return {key: {"column": q} if isinstance(q, str) else q for key, q in value.items()}
        return value

    @field_validator("measurements")
    @classmethod
    def _valid_measurements(cls, value: dict[str, Quantity]) -> dict[str, Quantity]:
        if not value:
            raise ValueError("at least one measurement is required")
        if len(value) > MAX_MEASUREMENTS:
            raise ValueError(f"at most {MAX_MEASUREMENTS} measurements")
        for key in value:
            if not 1 <= len(key) <= 64:
                raise ValueError(f"payload key '{key}' must have 1-64 characters")
        columns = [q.column for q in value.values()]
        duplicates = sorted({c for c in columns if columns.count(c) > 1})
        if duplicates:
            raise ValueError(f"columns used twice: {', '.join(duplicates)}")
        return value

    @model_validator(mode="after")
    def _timestamp_not_a_measurement(self) -> "Project":
        if self.timestamp in self.measurements:
            raise ValueError(f"'{self.timestamp}' is the timestamp key and cannot be a measurement")
        return self

    @model_validator(mode="after")
    def _forecaster_uses_known_measurements(self) -> "Project":
        if self.forecaster is not None:
            used = [*self.forecaster.targets, *(self.forecaster.inputs or ())]
            unknown = sorted(name for name in used if self.find(name) is None)
            if unknown:
                raise ValueError(f"forecaster: unknown measurements {', '.join(unknown)} (payload keys or columns)")
        return self

    @property
    def columns(self) -> list[str]:
        """Measurement columns of `<id>.measurements`, in manifest order."""
        return [q.column for q in self.measurements.values()]

    def find(self, name: str) -> tuple[str, Quantity] | None:
        """The measurement with this payload key or column, as (payload key, quantity)."""
        if name in self.measurements:
            return name, self.measurements[name]
        for key, quantity in self.measurements.items():
            if quantity.column == name:
                return key, quantity
        return None

    def key(self, name: str) -> str:
        """Payload key of a measurement given by key or column (raises `KeyError` when unknown)."""
        found = self.find(name)
        if found is None:
            raise KeyError(f"project '{self.id}' has no measurement '{name}'")
        return found[0]

    def column(self, name: str) -> str:
        """Column of a measurement given by key or column (raises `KeyError` when unknown)."""
        return self.measurements[self.key(name)].column

    @property
    def forecast_targets(self) -> list[str]:
        """Target columns of the forecaster (empty without one)."""
        return [self.column(t) for t in self.forecaster.targets] if self.forecaster else []

    def model_name(self, target: str, station: str) -> str:
        """Registered MLflow model name of one station and target column."""
        if self.forecaster is None:
            raise ValueError(f"project '{self.id}' has no forecaster")
        return self.forecaster.model.format(project=self.id, target=target, station=station)


def load_project(path: Path) -> Project:
    """Load one manifest and check that its id matches its folder name.

    Raises:
        ManifestError: the file is missing, is not valid YAML, or fails validation.
    """
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise ManifestError(f"{path}: {error}") from error
    if not isinstance(data, dict):
        raise ManifestError(f"{path}: expected a mapping at the top level")
    try:
        project = Project.model_validate(data)
    except ValidationError as error:
        raise ManifestError(f"{path}: {error}") from error
    if project.id != path.parent.name:
        raise ManifestError(f"{path}: id '{project.id}' must equal the folder name '{path.parent.name}'")
    return project


def load_projects(projects_dir: Path) -> dict[str, Project]:
    """Load every `<projects_dir>/<id>/project.yaml`, keyed by project id.

    Raises:
        ManifestError: the folder does not exist, holds no project, or a manifest is invalid.
    """
    if not projects_dir.is_dir():
        raise ManifestError(f"{projects_dir}: projects folder not found")
    projects = {}
    for path in sorted(projects_dir.glob(f"*/{MANIFEST_NAME}")):
        project = load_project(path)
        projects[project.id] = project
    if not projects:
        raise ManifestError(f"{projects_dir}: no */{MANIFEST_NAME} found")
    return projects
