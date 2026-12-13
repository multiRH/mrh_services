"""Load and validate project manifests.

A project joins the platform with one folder, `projects/<id>/`, holding `project.yaml` (this model) and
optionally Grafana dashboards (`*.json`). The project id becomes the database schema, the MQTT topic prefix and
the Grafana folder, so it is restricted to safe identifiers.
"""

import re
import string
from pathlib import Path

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


class Forecaster(BaseModel):
    """How the platform forecasts a project (optional section `forecaster:`).

    The forecaster runs in its own container: the project's image (code and dependencies, never the model), or
    the generic platform forecaster image when `image` is omitted. It serves the MLflow model
    `model.format(project=..., target=..., station=...)` at `alias`, and the platform scheduler calls it every
    `interval_minutes` with the last `window` steps of `inputs` per station.

    Attributes:
        image: image without tag (e.g. `ghcr.io/multirh/aq-forecasting`); `None` = generic forecaster image.
        tag: image tag, required with `image`; bumped by a reviewed pull request.
        model: registered model name template with `{station}` and optionally `{project}`, `{target}`.
        alias: MLflow alias that is served.
        targets: measurement columns to forecast.
        inputs: measurement columns fed to the model; `None` = all measurement columns.
        frequency_minutes: step size; measurements are averaged per step.
        window: input steps per forecast.
        horizon: forecast steps the model returns.
        interval_minutes: how often forecasts are issued.
        memory_mb: memory limit of the forecaster container.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    image: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9._/-]{0,199}$")
    tag: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
    model: str = Field(default="{project}-{target}-{station}", min_length=1, max_length=200)
    alias: str = Field(default="champion", pattern=r"^[A-Za-z0-9_-]{1,64}$")
    targets: list[str] = Field(min_length=1, max_length=10)
    inputs: list[str] | None = Field(default=None, min_length=1, max_length=50)
    frequency_minutes: int = Field(ge=1, le=1440)
    window: int = Field(ge=1, le=10000)
    horizon: int = Field(ge=1, le=1000)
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
        return self


class Project(BaseModel):
    """One project's manifest.

    Attributes:
        id: project id; the folder name, schema name and MQTT topic prefix.
        title: human-readable name.
        timestamp: payload key holding the RFC 3339 time of a reading.
        measurements: payload key -> column of `<id>.measurements`; values are stored as double precision.
        compress_after_days: compress chunks older than this.
        retention_days: drop raw rows older than this; `None` keeps everything.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=PROJECT_ID_PATTERN)
    title: str = Field(min_length=1, max_length=100)
    timestamp: str = Field(default="ts", min_length=1, max_length=64)
    measurements: dict[str, str]
    compress_after_days: int = Field(default=30, ge=1, le=3650)
    retention_days: int | None = Field(default=None, ge=1, le=36500)
    forecaster: Forecaster | None = None

    @field_validator("id")
    @classmethod
    def _not_reserved(cls, value: str) -> str:
        if value in RESERVED_IDS or value.startswith(RESERVED_PREFIXES):
            raise ValueError(f"'{value}' is reserved")
        return value

    @field_validator("measurements")
    @classmethod
    def _valid_measurements(cls, value: dict[str, str]) -> dict[str, str]:
        if not value:
            raise ValueError("at least one measurement is required")
        if len(value) > MAX_MEASUREMENTS:
            raise ValueError(f"at most {MAX_MEASUREMENTS} measurements")
        for key, column in value.items():
            if not 1 <= len(key) <= 64:
                raise ValueError(f"payload key '{key}' must have 1-64 characters")
            if not COLUMN_PATTERN.match(column):
                raise ValueError(f"column '{column}': lower-case letters, digits and _, starting with a letter")
            if column in RESERVED_COLUMNS:
                raise ValueError(f"column '{column}' is reserved")
        columns = list(value.values())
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
    def _forecaster_uses_known_columns(self) -> "Project":
        if self.forecaster is not None:
            columns = set(self.measurements.values())
            used = set(self.forecaster.targets) | set(self.forecaster.inputs or ())
            unknown = sorted(used - columns)
            if unknown:
                raise ValueError(f"forecaster: unknown columns {', '.join(unknown)} (use measurement columns)")
        return self

    @property
    def columns(self) -> list[str]:
        """Measurement columns of `<id>.measurements`, in manifest order."""
        return list(self.measurements.values())

    @property
    def forecast_inputs(self) -> list[str]:
        """Columns fed to the forecaster (all measurement columns unless `forecaster.inputs` is set)."""
        if self.forecaster is None:
            return []
        return list(self.forecaster.inputs or self.columns)

    def model_name(self, target: str, station: str) -> str:
        """Registered MLflow model name of one station and target."""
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
