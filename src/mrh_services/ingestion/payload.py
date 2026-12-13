"""Validate an MQTT message and turn it into a measurement row.

Topic: `<project>/<station>/measurements`. Payload: a JSON object with the project's timestamp key (RFC 3339,
with a time zone) and any of its measurement keys as numbers; `null` or a missing key is stored as NULL. Unknown
keys are ignored; anything else invalid is rejected with a message that says why. Values are stored raw: valid
ranges are applied when reading (`<id>.valid_measurements`), so one bad sensor value never drops a message.
"""

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from mrh_services.projects.manifest import Project

MAX_PAYLOAD_BYTES = 16 * 1024
STATION_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TOPIC_SUFFIX = "measurements"


class InvalidMessage(ValueError):
    """The message cannot be stored; the text says why."""


@dataclass(frozen=True)
class Measurement:
    """One validated reading: `values` maps column names to numbers."""

    project: str
    station: str
    time: datetime
    values: dict[str, float]


def parse_topic(topic: str) -> tuple[str, str]:
    """Split `<project>/<station>/measurements` into project id and station id."""
    parts = topic.split("/")
    if len(parts) != 3 or parts[2] != TOPIC_SUFFIX:
        raise InvalidMessage(f"topic '{topic}' is not <project>/<station>/{TOPIC_SUFFIX}")
    project, station = parts[0], parts[1]
    if not STATION_PATTERN.match(station):
        raise InvalidMessage(f"station '{station}': letters, digits, _ and - only (at most 64)")
    return project, station


def _number(key: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise InvalidMessage(f"'{key}' must be a number, got {type(value).__name__}")
    number = float(value)
    if not math.isfinite(number):
        raise InvalidMessage(f"'{key}' must be finite")
    return number


def parse_message(
    topic: str,
    payload: bytes,
    projects: dict[str, Project],
    now: datetime,
    max_future: timedelta = timedelta(minutes=5),
) -> Measurement:
    """Validate one message against its project's manifest.

    Args:
        topic: MQTT topic.
        payload: raw message body.
        projects: known projects by id.
        now: current time (timezone-aware), to reject readings from the future.
        max_future: tolerated clock skew of a station.

    Raises:
        InvalidMessage: with the reason.
    """
    project_id, station = parse_topic(topic)
    project = projects.get(project_id)
    if project is None:
        raise InvalidMessage(f"unknown project '{project_id}'")
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise InvalidMessage(f"payload larger than {MAX_PAYLOAD_BYTES} bytes")
    try:
        data = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InvalidMessage(f"payload is not JSON: {error}") from error
    if not isinstance(data, dict):
        raise InvalidMessage("payload must be a JSON object")

    raw_time = data.get(project.timestamp)
    if not isinstance(raw_time, str):
        raise InvalidMessage(f"'{project.timestamp}' (RFC 3339 time) is missing")
    try:
        time = datetime.fromisoformat(raw_time)
    except ValueError as error:
        raise InvalidMessage(f"'{project.timestamp}' is not an RFC 3339 time: {raw_time}") from error
    if time.tzinfo is None:
        raise InvalidMessage(f"'{project.timestamp}' needs a time zone, e.g. 'Z' for UTC")
    if time > now + max_future:
        raise InvalidMessage(f"'{project.timestamp}' is in the future: {raw_time}")

    values = {
        quantity.column: _number(key, data[key])
        for key, quantity in project.measurements.items()
        if key in data and data[key] is not None
    }
    if not values:
        raise InvalidMessage(f"no known measurement ({', '.join(project.measurements)})")
    return Measurement(project=project_id, station=station, time=time, values=values)
