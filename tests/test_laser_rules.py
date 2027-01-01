"""Laser 0 is all-off only, and only one laser may be on at a time."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import backend.server as server
from scanner.common import HardwareClient, load_config

ROOT = Path(__file__).resolve().parent.parent
CONTROLLER = ROOT / "firmware" / "controller" / "controller.ino"


def _cfg(tmp_path: Path) -> dict:
    cfg = load_config()
    cfg["paths"]["calib_dir"] = str(tmp_path / "calib")
    cfg["paths"]["scans_dir"] = str(tmp_path / "scans")
    cfg["paths"]["data_dir"] = str(tmp_path / "data")
    cfg["paths"]["sample_ply"] = str(tmp_path / "demo.ply")
    cfg["kiosk"]["demo_mode_default"] = True
    cfg["server"]["trusted_ips"] = ["127.0.0.1", "testserver", "testclient"]
    return cfg


@pytest.fixture()
def client(tmp_path):
    with TestClient(server.create_app(_cfg(tmp_path))) as test_client:
        yield test_client


def test_api_rejects_laser_zero_on(client) -> None:
    response = client.post("/api/hardware/laser", json={"id": 0, "on": True})
    assert response.status_code == 400
    assert response.json()["detail"] == "Laser id 0 is all-off only."


def test_api_rejects_unknown_laser_id(client) -> None:
    response = client.post("/api/hardware/laser", json={"id": 4, "on": True})
    assert response.status_code == 400


def test_api_accepts_one_laser_on(client) -> None:
    response = client.post("/api/hardware/laser", json={"id": 2, "on": True})
    assert response.status_code == 200
    assert response.json() == {"id": 2, "on": True}


def test_hardware_client_rejects_laser_zero_on() -> None:
    cfg = load_config()
    cfg["hardware"]["wifi_password"] = "test-wifi-password"
    cfg["hardware"]["api_secret"] = "test-api-secret"
    hardware = HardwareClient(cfg)
    with pytest.raises(ValueError):
        hardware.set_laser(0, True)
    with pytest.raises(ValueError):
        hardware.set_laser(4, True)


def test_firmware_has_all_off_only_and_single_laser_rule() -> None:
    text = CONTROLLER.read_text(encoding="utf-8")
    assert 'server.send(400, "text/plain", "error id=0 is all-off only");' in text
    assert "setLaser(i, i == id - 1);" in text


def test_firmware_turns_lasers_off_before_motion() -> None:
    text = CONTROLLER.read_text(encoding="utf-8")
    for handler in ("handleStep", "handleGoto", "handleZero", "handleRelease"):
        start = text.index(f"void {handler}()")
        end = text.find("\nvoid ", start + 1)
        assert "allLasersOff();" in text[start : end if end != -1 else len(text)], handler


def test_step_route_clears_active_laser(client) -> None:
    client.post("/api/hardware/laser", json={"id": 1, "on": True})
    assert client.get("/api/health").json()["state"]["active_laser"] == 1
    client.post("/api/hardware/step", json={"deg": 2})
    assert client.get("/api/health").json()["state"]["active_laser"] == 0
