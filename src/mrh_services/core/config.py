"""Settings read from the environment (set by compose.yaml from .env)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    """A required setting is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    """Settings of the platform services.

    Attributes:
        database_url: libpq connection string of the `platform` database.
        projects_dir: folder with one sub-folder per project (`<id>/project.yaml`).
        mqtt_host: broker host on the internal network.
        mqtt_port: plain MQTT port (internal only; stations use MQTTS on 8883).
        mqtt_user: broker user of the ingestion service.
        mqtt_password: its password.
        max_future_seconds: readings further in the future than this are rejected (clock errors).
    """

    database_url: str
    projects_dir: Path
    mqtt_host: str = "mosquitto"
    mqtt_port: int = 1883
    mqtt_user: str = "ingest"
    mqtt_password: str = ""
    max_future_seconds: int = 300

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        """Build the settings from environment variables.

        Raises:
            ConfigError: `DATABASE_URL` is missing, or a number is not a number.
        """
        env = os.environ if env is None else env
        database_url = env.get("DATABASE_URL", "").strip()
        if not database_url:
            raise ConfigError("DATABASE_URL is not set")
        try:
            mqtt_port = int(env.get("MQTT_PORT", "1883"))
            max_future = int(env.get("MAX_FUTURE_SECONDS", "300"))
        except ValueError as error:
            raise ConfigError(f"MQTT_PORT and MAX_FUTURE_SECONDS must be integers: {error}") from error
        return cls(
            database_url=database_url,
            projects_dir=Path(env.get("PROJECTS_DIR", "projects")),
            mqtt_host=env.get("MQTT_HOST", "mosquitto"),
            mqtt_port=mqtt_port,
            mqtt_user=env.get("MQTT_USER", "ingest"),
            mqtt_password=env.get("MQTT_PASSWORD", ""),
            max_future_seconds=max_future,
        )
