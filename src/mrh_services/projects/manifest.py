"""Load and validate project manifests.

A project joins the platform with one folder, `projects/<id>/`, holding `project.yaml` (this model) and
optionally Grafana dashboards (`*.json`). The project id becomes the database schema, the MQTT topic prefix and
the Grafana folder, so it is restricted to safe identifiers.
"""

import re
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


class ManifestError(ValueError):
    """A manifest is missing, unreadable or invalid."""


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
