"""Missing door or motor state must block motion instead of guessing it is safe."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import backend.server as server
from scanner.calibrate import _check_door_closed
from scanner.capture import _door_is_open
from scanner.common import HardwareClient, load_config


def _cfg(tmp_path: Path) -> dict:
    cfg = load_config()
    cfg["paths"]["calib_dir"] = str(tmp_path / "calib")
    cfg["paths"]["scans_dir"] = str(tmp_path / "scans")
    cfg["paths"]["data_dir"] = str(tmp_path / "data")
    cfg["paths"]["sample_ply"] = str(tmp_path / "demo.ply")
    cfg["kiosk"]["demo_mode_default"] = False
    cfg["server"]["trusted_ips"] = ["127.0.0.1", "testserver", "testclient"]
    return cfg


def _fake_hardware(status_factory):
    class FakeHardware:
        def __init__(self, cfg):
            pass

        def configure_turntable(self, hspr):
            pass

        def get_status(self, timeout_s=None):
            return status_factory()

    return FakeHardware


def test_missing_status_fields_are_unknown(tmp_path, monkeypatch) -> None:
    cfg = _cfg(tmp_path)
    cfg["hardware"]["wifi_password"] = "test-password"
    cfg["hardware"]["api_secret"] = "test-key"
    client = HardwareClient(cfg)

    class Session:
        def get(self, url, timeout=None):
            return SimpleNamespace(
                status_code=200,
                text="angle=0.00 lasers=0,0,0 lights=0 halfsteps=0",
                raise_for_status=lambda: None,
            )

    client.session = Session()
    status = client.get_status()
    assert status.door_open is None
    assert status.coils_energized is None


def test_scan_start_refuses_unknown_door(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        server,
        "HardwareClient",
        _fake_hardware(lambda: SimpleNamespace(door_open=None)),
    )
    with TestClient(server.create_app(_cfg(tmp_path))) as client:
        response = client.post("/api/scan/start", json={"name": "unknown_door"})
    assert response.status_code == 409
    assert "unknown" in response.json()["detail"].lower()


def test_scan_start_refuses_door_read_error(tmp_path, monkeypatch) -> None:
    def boom():
        raise RuntimeError("controller offline")

    monkeypatch.setattr(server, "HardwareClient", _fake_hardware(boom))
    with TestClient(server.create_app(_cfg(tmp_path))) as client:
        response = client.post("/api/scan/start", json={"name": "offline"})
    assert response.status_code == 503
    assert "cannot read" in response.json()["detail"].lower()


def test_resume_refuses_unknown_motor_state(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        server,
        "HardwareClient",
        _fake_hardware(lambda: SimpleNamespace(door_open=False, coils_energized=None)),
    )
    app = server.create_app(_cfg(tmp_path))
    with TestClient(app) as client:
        control = server.ScanControl()
        control.pause("door")
        app.state.hub.scan_control = control

        response = client.post("/api/scan/pause")

    assert response.status_code == 409
    assert response.json()["detail"] == "Motor state unknown. Stop and start a new scan."


def test_door_read_error_is_treated_as_open() -> None:
    class Offline:
        def get_status(self):
            raise RuntimeError("offline")

    class Unknown:
        def get_status(self):
            return SimpleNamespace(door_open=None)

    assert _door_is_open(Offline()) is True
    assert _door_is_open(Unknown()) is True


def test_glare_calibration_refuses_unknown_door() -> None:
    class Unknown:
        def get_status(self):
            return SimpleNamespace(door_open=None)

    with pytest.raises(RuntimeError, match="unknown"):
        _check_door_closed(Unknown())
