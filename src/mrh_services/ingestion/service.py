"""The ingestion service: subscribe to every project's measurements and store them.

Delivery: QoS 1 with a persistent session (fixed client id, no clean session), so the broker keeps messages
while the service is down. While the database is unreachable the service retries the current message with
backoff instead of dropping it; duplicates from redelivery are ignored by the table's primary key.
"""

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

import psycopg

from mrh_services.core.config import Settings
from mrh_services.ingestion.payload import InvalidMessage, Measurement, parse_message
from mrh_services.projects.manifest import Project

log = logging.getLogger(__name__)

SUBSCRIPTION = "+/+/measurements"
CLIENT_ID = "mrh-ingestion"
HEALTH_FILE = Path("/tmp/mqtt-connected")
MAX_BACKOFF_SECONDS = 30.0


class Writer(Protocol):
    def write(self, measurement: Measurement) -> None: ...


class IngestionService:
    """Validates and stores messages; independent of MQTT so it can be tested without a broker."""

    def __init__(
        self,
        projects: dict[str, Project],
        writer: Writer,
        max_future: timedelta = timedelta(minutes=5),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.projects = projects
        self.writer = writer
        self.max_future = max_future
        self._now = now
        self._sleep = sleep

    def handle(self, topic: str, payload: bytes) -> bool:
        """Store one message. Returns False if it was rejected (invalid or refused by the database)."""
        try:
            measurement = parse_message(topic, payload, self.projects, self._now(), self.max_future)
        except InvalidMessage as error:
            log.warning("rejected message on %s: %s", topic, error)
            return False
        delay = 1.0
        while True:
            try:
                self.writer.write(measurement)
                return True
            except psycopg.OperationalError as error:
                log.error("database unavailable (%s); retrying in %.0f s", error, delay)
                self._sleep(delay)
                delay = min(delay * 2, MAX_BACKOFF_SECONDS)
            except psycopg.Error as error:
                log.error("database refused message on %s: %s", topic, error)
                return False


def run(settings: Settings, service: IngestionService) -> None:  # pragma: no cover - needs a broker
    """Connect to the broker and process messages until stopped."""
    import paho.mqtt.client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=CLIENT_ID, clean_session=False)
    client.username_pw_set(settings.mqtt_user, settings.mqtt_password)

    def on_connect(client, _userdata, _flags, reason_code, _properties):
        if reason_code.is_failure:
            log.error("broker refused the connection: %s", reason_code)
            return
        client.subscribe(SUBSCRIPTION, qos=1)
        HEALTH_FILE.touch()
        log.info("connected to %s:%s, subscribed to %s", settings.mqtt_host, settings.mqtt_port, SUBSCRIPTION)

    def on_disconnect(_client, _userdata, _flags, reason_code, _properties):
        HEALTH_FILE.unlink(missing_ok=True)
        log.warning("disconnected from the broker: %s", reason_code)

    def on_message(_client, _userdata, message):
        service.handle(message.topic, message.payload)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.connect(settings.mqtt_host, settings.mqtt_port, keepalive=60)
    client.loop_forever(retry_first_connection=True)
