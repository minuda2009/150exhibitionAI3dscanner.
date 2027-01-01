"""
tests/test_hardware_client.py

What it does:
  Tests the local-secret refusal, camera key query strings, and secret masking in
  HTTP exception text and operator-facing event payloads.

How to run:
  python -m pytest tests/test_hardware_client.py
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

import pytest
import requests

from scanner.common import (
    DoorOpenError,
    EventEmitter,
    HardwareClient,
    REAL_HARDWARE_SECRETS_ERROR,
    load_config,
    mask_secrets,
)

TEST_PASSWORD = "test-password"
TEST_KEY = "test-api-key"


class FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "ok", content: bytes | None = None) -> None:
        self.status_code = status_code
        self.text = text
        self.content = content if content is not None else text.encode()

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error", response=self)


class RecordingSession:
    def __init__(self) -> None:
        self.urls: List[str] = []

    def get(self, url: str, timeout: Any = None) -> FakeResponse:
        self.urls.append(url)
        if url.endswith("/ping"):
            return FakeResponse(200, "pong cam1")
        if "/capture" in url:
            return FakeResponse(200, content=b"x" * 1200)
        return FakeResponse(200, "ok")


class FailingSession:
    def get(self, url: str, timeout: Any = None) -> FakeResponse:
        raise requests.ConnectionError(f"connection failed for {url}")


def _cfg() -> Dict[str, Any]:
    cfg = load_config()
    cfg["hardware"]["wifi_password"] = TEST_PASSWORD
    cfg["hardware"]["api_secret"] = TEST_KEY
    cfg["hardware"]["capture_retries"] = 1
    return cfg


@pytest.mark.parametrize("field", ["wifi_password", "api_secret"])
@pytest.mark.parametrize("value", ["", "CHANGE_ME"])
def test_real_hardware_refuses_missing_or_placeholder_secret(field: str, value: str) -> None:
    cfg = _cfg()
    cfg["hardware"][field] = value
    with pytest.raises(RuntimeError) as exc:
        HardwareClient(cfg)
    assert str(exc.value) == REAL_HARDWARE_SECRETS_ERROR


def test_camera_requests_include_key_except_ping() -> None:
    client = HardwareClient(_cfg())
    session = RecordingSession()
    client.session = session

    assert client.ping_camera(1) is True
    client.lock_camera(1)
    client.unlock_camera(1)
    assert len(client.capture_jpeg(1)) == 1200

    by_path = {url.split("?")[0].rsplit("/", 1)[-1]: url for url in session.urls}
    assert "key=" not in by_path["ping"]
    for route in ("capture", "lock", "unlock"):
        assert f"key={TEST_KEY}" in by_path[route]


def test_connection_error_text_masks_key() -> None:
    client = HardwareClient(_cfg())
    client.session = FailingSession()

    with pytest.raises(RuntimeError) as exc:
        client.get_status()

    message = str(exc.value)
    assert TEST_KEY not in message
    assert "key=***" in message


def test_event_emitter_masks_key_for_operator_payloads() -> None:
    cfg = _cfg()
    client = HardwareClient(cfg)
    events: List[Dict[str, Any]] = []
    emitter = EventEmitter(
        callback=lambda event_type, payload: events.append({"type": event_type, **payload}),
        redact=lambda text: mask_secrets(text, cfg),
    )
    url = client._controller_url("/status")

    emitter.error(f"Request failed: {url}", fix=f"Check {url}")

    encoded = json.dumps(events)
    assert TEST_KEY not in encoded
    assert "key=***" in encoded


class StatusSession:
    def __init__(self, text: str) -> None:
        self.text = text

    def get(self, url: str, timeout: Any = None) -> FakeResponse:
        return FakeResponse(200, self.text)


def test_get_status_parses_door_open_and_coils() -> None:
    client = HardwareClient(_cfg())
    client.session = StatusSession(
        "angle=12.00 lasers=0,0,0 lights=0 halfsteps=100 target=12.0000 "
        "hspr=57567.4124 boot=1a2b3c4d reset=1 uptime_ms=9999 door_open=1 coils=0"
    )

    status = client.get_status()

    assert status.door_open is True
    assert status.coils_energized is False


def test_release_motor_turns_lasers_off_first() -> None:
    client = HardwareClient(_cfg())
    session = RecordingSession()
    client.session = session

    client.release_motor()

    assert any("/laser?id=0&on=0" in url for url in session.urls)
    assert any("/release" in url for url in session.urls)


def test_door_open_error_is_raised_for_laser_on() -> None:
    client = HardwareClient(_cfg())

    class DoorSession:
        def get(self, url: str, timeout: Any = None) -> FakeResponse:
            return FakeResponse(409, "error 409 door open")

    client.session = DoorSession()
    with pytest.raises(DoorOpenError) as exc:
        client.set_laser(1, True)
    assert "door open" in str(exc.value)
