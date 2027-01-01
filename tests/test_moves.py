"""
tests/test_moves.py

What it does:
  Tests the turntable move logic without ESP32 hardware. A small in-process fake
  controller speaks the same plain-text HTTP API as controller.ino, including the
  new /goto, /status fields and boot id. It can drop a request before it moves or
  drop the reply after it moved, which is the exact failure that used to make the
  plate move twice.

How to run:
  python -m pytest tests/test_moves.py
"""

from __future__ import annotations

import logging
import urllib.parse

import pytest
import requests

from scanner.common import (
    ControllerRestartedError,
    HardwareClient,
    MOVE_TIMEOUT_BASE_S,
    MOVE_TIMEOUT_PER_DEG_S,
    load_config,
)

HSPR = 48761.90476190476


class FakeResponse:
    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text
        self.content = text.encode()

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error", response=self)


class FakeController:
    """In-memory controller with the real API shape and selectable network faults."""

    def __init__(self) -> None:
        self.hspr = HSPR
        self.halfsteps = 0
        self.target = 0.0
        self.boot = "1a2b3c4d"
        self.reset_reason = 1
        self.lasers = [False, False, False]
        self.lights = False
        self.moves = 0
        self.goto_targets = []
        self.timeouts = []
        self.all_off_calls = 0
        self.drop_before_move = False
        self.drop_after_move = False
        self.goto_supported = True
        self.coils_energized = False
        self.move_in_progress = False

    def angle(self) -> float:
        return self.halfsteps * 360.0 / self.hspr

    def status_text(self) -> str:
        return (
            f"angle={self.angle():.2f} lasers={int(self.lasers[0])},{int(self.lasers[1])},"
            f"{int(self.lasers[2])} lights={int(self.lights)} halfsteps={self.halfsteps} "
            f"target={self.target:.4f} hspr={self.hspr:.4f} boot={self.boot} "
            f"reset={self.reset_reason} uptime_ms=1234"
        )

    def get(self, url: str, timeout=None) -> FakeResponse:
        parsed = urllib.parse.urlparse(url)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        if "key" not in query:
            return FakeResponse(403, "error 403 forbidden invalid key")

        path = parsed.path
        if path == "/status":
            return FakeResponse(200, self.status_text())
        if path == "/zero":
            self.halfsteps = 0
            self.target = 0.0
            return FakeResponse(200, "ok zero 0.00")
        if path == "/all_off":
            self.lasers = [False, False, False]
            self.lights = False
            self.coils_energized = False
            self.all_off_calls += 1
            return FakeResponse(200, "ok all_off")
        if path == "/laser":
            laser_id = int(query["id"])
            if laser_id == 0:
                self.lasers = [query["on"] == "1"] * 3
            else:
                self.lasers[laser_id - 1] = query["on"] == "1"
            return FakeResponse(200, "ok")
        if path == "/lights":
            self.lights = query["on"] == "1"
            return FakeResponse(200, "ok")
        if path == "/release":
            self.coils_energized = False
            return FakeResponse(200, "ok released")
        if path == "/config":
            if self.coils_energized or self.move_in_progress:
                return FakeResponse(409, "error coils energised or move running; release the motor first")
            value = float(query["hspr"])
            if not 1000.0 <= value <= 200000.0:
                return FakeResponse(400, "error hspr must satisfy 1000 <= hspr <= 200000")
            self.hspr = value
            self.halfsteps = 0
            self.target = 0.0
            return FakeResponse(200, f"ok config hspr={value:.4f} angle=0.00")
        if path == "/goto":
            if not self.goto_supported:
                return FakeResponse(404, "error unknown endpoint")
            return self._move(float(query["deg"]), timeout, absolute=True)
        if path == "/step":
            return self._move(float(query["deg"]), timeout, absolute=False)
        return FakeResponse(404, "error unknown endpoint")

    def _move(self, value: float, timeout, absolute: bool) -> FakeResponse:
        if self.drop_before_move:
            self.drop_before_move = False
            raise requests.ConnectionError("simulated drop before the move")
        self.timeouts.append(timeout)

        if absolute:
            self.goto_targets.append(value)
            if value - self.angle() > 90.05:
                return FakeResponse(400, "error single move above 90 deg")
            target_halfsteps = round(value * self.hspr / 360.0)
            delta = target_halfsteps - self.halfsteps
            if delta < -1:
                return FakeResponse(400, "error target is behind current angle")
            if delta > 0:
                self.halfsteps += delta
                self.moves += 1
                self.coils_energized = True
            self.target = value
        else:
            delta = round(value * self.hspr / 360.0)
            if delta > 0:
                self.halfsteps += delta
                self.moves += 1
                self.coils_energized = True
            self.target = self.angle()

        if self.drop_after_move:
            self.drop_after_move = False
            raise requests.Timeout("simulated lost reply")
        return FakeResponse(200, f"done {self.angle():.2f}")


@pytest.fixture()
def client_and_fake():
    cfg = load_config()
    cfg["hardware"]["wifi_password"] = "test-password"
    cfg["hardware"]["api_secret"] = "test-api-key"
    client = HardwareClient(cfg)
    fake = FakeController()
    client.session = fake
    return client, fake


def test_status_parses_new_fields(client_and_fake) -> None:
    client, fake = client_and_fake
    status = client.get_status()
    assert status.halfsteps == 0
    assert status.target_deg == pytest.approx(0.0)
    assert status.boot == fake.boot
    assert status.reset_reason == 1
    assert status.uptime_ms == 1234


def test_lost_reply_after_move_does_not_double_move(client_and_fake) -> None:
    client, fake = client_and_fake
    client.zero_plate()

    fake.drop_after_move = True
    angle = client.step_deg(2.0)

    assert fake.moves == 1
    assert fake.halfsteps == round(2.0 * fake.hspr / 360.0)
    assert angle == pytest.approx(2.0, abs=0.01)


def test_lost_request_before_move_is_retried_once(client_and_fake) -> None:
    client, fake = client_and_fake
    client.zero_plate()

    fake.drop_before_move = True
    angle = client.step_deg(2.0)

    assert fake.moves == 1
    assert angle == pytest.approx(2.0, abs=0.01)


def test_repeated_goto_same_target_moves_once(client_and_fake) -> None:
    client, fake = client_and_fake
    client.zero_plate()

    client.goto_deg(2.0)
    client.goto_deg(2.0)

    assert fake.moves == 1
    assert len(fake.goto_targets) == 1


def test_step_deg_uses_controller_target_not_rounded_angle(client_and_fake) -> None:
    client, fake = client_and_fake
    client.zero_plate()
    fake.target = 10.0049
    fake.halfsteps = round(fake.target * fake.hspr / 360.0)

    client.step_deg(2.0)

    assert fake.goto_targets[-1] == pytest.approx(12.0049, abs=1e-4)


def test_move_timeout_scales_with_distance(client_and_fake) -> None:
    client, fake = client_and_fake
    client.zero_plate()

    client.goto_deg(2.0)
    assert fake.timeouts[-1] == pytest.approx(MOVE_TIMEOUT_BASE_S + 2.0 * MOVE_TIMEOUT_PER_DEG_S)

    client.goto_deg(47.0)
    assert fake.timeouts[-1] == pytest.approx(
        MOVE_TIMEOUT_BASE_S + 45.0 * MOVE_TIMEOUT_PER_DEG_S, abs=0.01
    )


def test_single_move_above_90_deg_is_refused(client_and_fake) -> None:
    client, _fake = client_and_fake
    with pytest.raises(ValueError):
        client.goto_deg(91.0)


def test_exact_quarter_turns_cover_one_revolution(client_and_fake) -> None:
    client, fake = client_and_fake
    client.zero_plate()

    for target in (90.0, 180.0, 270.0, 360.0):
        client.goto_deg(target)

    assert fake.moves == 4
    assert fake.angle() == pytest.approx(360.0, abs=0.01)


def test_config_refused_during_a_move_or_with_coils_energised(client_and_fake) -> None:
    client, fake = client_and_fake
    client.zero_plate()
    client.goto_deg(2.0)  # leaves the coils energised, like the real controller
    fake.move_in_progress = True

    with pytest.raises(RuntimeError, match="release the motor"):
        client.set_hspr(58000.0)

    fake.move_in_progress = False
    client.configure_turntable(58000.0)  # release, config, zero
    assert fake.hspr == pytest.approx(58000.0)
    assert fake.halfsteps == 0
    assert fake.coils_energized is False


def test_old_firmware_falls_back_to_step_with_warning(client_and_fake, caplog) -> None:
    client, fake = client_and_fake
    client.zero_plate()
    fake.goto_supported = False

    with caplog.at_level(logging.WARNING):
        angle = client.step_deg(2.0)

    assert fake.moves == 1
    assert angle == pytest.approx(2.0, abs=0.01)
    assert client._legacy_warned is True
    assert "Reflash" in caplog.text


def test_controller_restart_mid_scan_aborts_and_turns_lasers_off(client_and_fake) -> None:
    client, fake = client_and_fake
    client.zero_plate()
    fake.lasers[0] = True
    fake.lights = True

    fake.boot = "deadbeef"
    fake.reset_reason = 9  # brownout
    with pytest.raises(ControllerRestartedError) as excinfo:
        client.step_deg(2.0)

    message = str(excinfo.value)
    assert "Controller restarted" in message
    assert "brownout (9)" in message
    assert "Check the 5 V supply" in message
    assert fake.moves == 0
    assert fake.lasers == [False, False, False]
    assert fake.lights is False
    assert fake.all_off_calls >= 1
