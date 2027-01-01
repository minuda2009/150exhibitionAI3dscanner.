"""Laser leases must expire well before the motor/lights watchdog."""

from __future__ import annotations

from pathlib import Path

CONTROLLER = Path(__file__).resolve().parent.parent / "firmware" / "controller" / "controller.ino"


def test_laser_watchdog_is_shorter_than_motor_watchdog() -> None:
    text = CONTROLLER.read_text(encoding="utf-8")
    assert "const unsigned long WATCHDOG_TIMEOUT_MS = 30000UL;" in text
    assert "const unsigned long LASER_TIMEOUT_MS = 10000UL;" in text
    assert "lastLaserCommandMs" in text
    assert "anyLaserOn && (millis() - lastLaserCommandMs >= LASER_TIMEOUT_MS)" in text
    assert "(lightsOn || coilsEnergized) && (millis() - lastCommandMs >= WATCHDOG_TIMEOUT_MS)" in text
    assert "10s laser watchdog timeout: lasers OFF." in text
    assert "30s watchdog timeout: lights OFF and coils released." in text
