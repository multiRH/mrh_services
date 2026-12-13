"""Tests of MQTT message validation."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from mrh_services.ingestion.payload import MAX_PAYLOAD_BYTES, InvalidMessage, parse_message, parse_topic

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def parse(project, payload, topic="aq/PGB/measurements"):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return parse_message(topic, body, {"aq": project}, NOW)


def test_valid_message(project):
    m = parse(project, {"ts": "2026-12-08T11:59:00Z", "TEM": 21.4, "CO2": 612, "EXTRA": "ignored"})
    assert (m.project, m.station) == ("aq", "PGB")
    assert m.time == datetime(2026, 12, 8, 11, 59, tzinfo=UTC)
    assert m.values == {"tem": 21.4, "co2": 612.0}


def test_null_values_are_skipped(project):
    assert parse(project, {"ts": "2026-12-08T11:59:00Z", "TEM": None, "CO2": 1}).values == {"co2": 1.0}


def test_small_clock_skew_is_accepted(project):
    assert parse(project, {"ts": "2026-12-08T12:04:00+00:00", "CO2": 1}).values == {"co2": 1.0}


@pytest.mark.parametrize(
    ("topic", "message"),
    [
        ("aq/PGB", "is not"),
        ("aq/PGB/status", "is not"),
        ("aq/a/b/measurements", "is not"),
        ("aq/P G B/measurements", "station"),
        ("noise/PGB/measurements", "unknown project"),
    ],
)
def test_invalid_topics(project, topic, message):
    with pytest.raises(InvalidMessage, match=message):
        parse(project, {"ts": "2026-12-08T11:59:00Z", "CO2": 1}, topic=topic)


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (b"not json", "not JSON"),
        (b"\xff\xfe", "not JSON"),
        ([1, 2], "JSON object"),
        ({"CO2": 1}, "missing"),
        ({"ts": 5, "CO2": 1}, "missing"),
        ({"ts": "yesterday", "CO2": 1}, "RFC 3339"),
        ({"ts": "2026-12-08T11:59:00", "CO2": 1}, "time zone"),
        ({"ts": "2026-12-08T12:06:00Z", "CO2": 1}, "future"),
        ({"ts": "2026-12-08T11:59:00Z", "CO2": "612"}, "number"),
        ({"ts": "2026-12-08T11:59:00Z", "CO2": True}, "number"),
        ({"ts": "2026-12-08T11:59:00Z", "OTHER": 1}, "no known measurement"),
    ],
)
def test_invalid_payloads(project, payload, message):
    with pytest.raises(InvalidMessage, match=message):
        parse(project, payload)


def test_non_finite_number_is_rejected(project):
    with pytest.raises(InvalidMessage, match="finite"):
        parse(project, b'{"ts": "2026-12-08T11:59:00Z", "CO2": NaN}')


def test_payload_size_limit(project):
    with pytest.raises(InvalidMessage, match="larger"):
        parse(project, b" " * (MAX_PAYLOAD_BYTES + 1))


def test_custom_future_tolerance(project):
    body = json.dumps({"ts": "2026-12-08T12:01:00Z", "CO2": 1}).encode()
    with pytest.raises(InvalidMessage, match="future"):
        parse_message("aq/PGB/measurements", body, {"aq": project}, NOW, max_future=timedelta(0))


def test_parse_topic():
    assert parse_topic("aq/st-1_A/measurements") == ("aq", "st-1_A")
