"""
tests/test_backend.py

What it does:
  Tests the startup turntable-scale migration and the demo-mode bypass of the
  stale-calibration scan block, without real hardware.

How to run:
  python -m pytest tests/test_backend.py
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import requests
from fastapi.testclient import TestClient

import backend.server as server
from scanner.common import load_config


def _write_calib(path: Path, **extra) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "R_table": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
        "t_table": [0.0, 0.0, 0.0],
        "rotation_sign": 1,
    }
    data.update(extra)
    path.write_text(json.dumps(data), encoding="utf-8")


def _temp_cfg(tmp_path: Path) -> dict:
    cfg = load_config()
    cfg["paths"]["calib_dir"] = str(tmp_path / "calib")
    cfg["paths"]["scans_dir"] = str(tmp_path / "scans")
    cfg["paths"]["sample_ply"] = str(tmp_path / "demo.ply")
    cfg["kiosk"]["demo_mode_default"] = False
    cfg["server"]["trusted_ips"] = ["127.0.0.1", "testserver", "testclient"]
    return cfg


def test_migration_marks_unknown_or_different_hspr(tmp_path: Path) -> None:
    cfg = _temp_cfg(tmp_path)
    current = float(cfg["hardware"]["halfsteps_per_plate_rev"])
    _write_calib(tmp_path / "calib" / "cam1.json", hspr_at_capture=current - 1000.0)
    _write_calib(tmp_path / "calib" / "cam2.json", hspr_at_capture=current)
    _write_calib(tmp_path / "calib" / "cam3.json")  # no hspr_at_capture = unknown

    stale = server.migrate_turntable_hspr(cfg)

    assert stale == [1, 3]
    cam1 = json.loads((tmp_path / "calib" / "cam1.json").read_text())
    cam2 = json.loads((tmp_path / "calib" / "cam2.json").read_text())
    cam3 = json.loads((tmp_path / "calib" / "cam3.json").read_text())
    assert cam1["turntable_stale"] is True
    assert cam1["turntable_check"] is None
    assert not cam2.get("turntable_stale")
    assert cam3["turntable_stale"] is True


def test_demo_mode_ignores_stale_turntable(tmp_path: Path, monkeypatch) -> None:
    cfg = _temp_cfg(tmp_path)
    _write_calib(
        tmp_path / "calib" / "cam1.json",
        hspr_at_capture=float(cfg["hardware"]["halfsteps_per_plate_rev"]),
        turntable_stale=True,
    )

    class FakeHardware:
        def __init__(self, cfg):
            pass

        def configure_turntable(self, hspr):
            pass

    monkeypatch.setattr(server, "HardwareClient", FakeHardware)
    monkeypatch.setattr(
        server.ScannerHub,
        "start_background_job",
        lambda self, name, target, setup=None: setup() if setup else None,
    )

    app = server.create_app(cfg)
    with TestClient(app) as client:
        blocked = client.post("/api/scan/start", json={"name": "real"})
        assert blocked.status_code == 409
        assert blocked.json()["detail"] == (
            "Turntable scale changed. Redo the turntable step for all 3 cameras."
        )

        demo = client.post("/api/scan/start", json={"name": "demo", "demo": True})
        assert demo.status_code == 200
        assert demo.json()["demo"] is True


def test_network_prefers_configured_cloud_quiz(tmp_path: Path, monkeypatch) -> None:
    cfg = _temp_cfg(tmp_path)
    cfg["quiz"]["public_url"] = "https://quiz.example.com"

    class FakeHardware:
        def __init__(self, cfg):
            pass

        def check_health(self):
            return {"controller": True, "cameras": {"1": True, "2": True, "3": True}}

    monkeypatch.setattr(server, "HardwareClient", FakeHardware)
    monkeypatch.setattr(server, "check_internet_reachable", lambda cfg: {"reachable": True})
    monkeypatch.setattr(
        server,
        "get_local_ipv4_addresses",
        lambda: [{"ip": "192.168.4.2", "name": "Wi-Fi"}],
    )

    app = server.create_app(cfg)
    with TestClient(app) as client:
        data = client.get("/api/network").json()

    assert data["quiz_url"] == "https://quiz.example.com"
    assert data["quiz_cloud_url"] == "https://quiz.example.com"
    assert data["quiz_local_url"] == "http://192.168.4.2:8000/quiz"


def test_network_falls_back_to_local_quiz(tmp_path: Path, monkeypatch) -> None:
    cfg = _temp_cfg(tmp_path)
    cfg["quiz"]["public_url"] = ""

    class FakeHardware:
        def __init__(self, cfg):
            pass

        def check_health(self):
            return {"controller": True, "cameras": {"1": True, "2": True, "3": True}}

    monkeypatch.setattr(server, "HardwareClient", FakeHardware)
    monkeypatch.setattr(server, "check_internet_reachable", lambda cfg: {"reachable": False})
    monkeypatch.setattr(
        server,
        "get_local_ipv4_addresses",
        lambda: [{"ip": "192.168.4.2", "name": "Wi-Fi"}],
    )

    app = server.create_app(cfg)
    with TestClient(app) as client:
        data = client.get("/api/network").json()

    assert data["quiz_url"] == data["quiz_local_url"]
    assert data["quiz_cloud_url"] == ""


def _temp_cfg_without_local(tmp_path: Path) -> dict:
    source = Path(__file__).resolve().parent.parent / "config.json"
    config_path = tmp_path / "config.json"
    config_path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    cfg = load_config(config_path)
    cfg["paths"]["calib_dir"] = str(tmp_path / "calib")
    cfg["paths"]["scans_dir"] = str(tmp_path / "scans")
    cfg["paths"]["data_dir"] = str(tmp_path / "data")
    cfg["paths"]["sample_ply"] = str(tmp_path / "demo.ply")
    cfg["kiosk"]["demo_mode_default"] = True
    cfg["server"]["trusted_ips"] = ["127.0.0.1", "testserver", "testclient"]
    cfg["server"]["demo_step_delay_s"] = 0.001
    return cfg


def test_demo_scan_completes_without_config_local(tmp_path: Path, monkeypatch) -> None:
    cfg = _temp_cfg_without_local(tmp_path)

    class FailHardware:
        def __init__(self, cfg):
            raise AssertionError("real hardware must not be used in demo mode")

    monkeypatch.setattr(server, "HardwareClient", FailHardware)

    app = server.create_app(cfg)
    with TestClient(app) as client:
        assert client.post("/api/demo?enabled=true").status_code == 200
        started = client.post("/api/scan/start", json={"name": "demo", "demo": True, "quick": True})
        assert started.status_code == 200
        assert started.json()["demo"] is True

        state = {}
        deadline = time.time() + 20
        while time.time() < deadline:
            state = client.get("/api/health").json()["state"]
            if state.get("mode") == "result":
                break
            time.sleep(0.02)

        assert state.get("mode") == "result"
        assert state["active_result"]["scan_name"] == "demo_cube"


def test_websocket_error_masks_connection_error(tmp_path: Path, monkeypatch) -> None:
    cfg = _temp_cfg(tmp_path)
    cfg["hardware"]["wifi_password"] = "test-password"
    cfg["hardware"]["api_secret"] = "test-api-key"
    secret = cfg["hardware"]["api_secret"]

    def fail_sweep(*args, **kwargs):
        raise requests.ConnectionError(
            f"connection failed for http://192.168.4.1/status?key={secret}"
        )

    class FakeHardware:
        def __init__(self, cfg):
            pass

        def configure_turntable(self, hspr):
            pass

        def all_off(self):
            pass

    monkeypatch.setattr(server, "HardwareClient", FakeHardware)
    monkeypatch.setattr(server, "capture_turntable_sweep", fail_sweep)

    app = server.create_app(cfg)
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            snapshot = ws.receive_json()
            assert snapshot["type"] == "state_snapshot"

            started = client.post("/api/calibration/1/turntable")
            assert started.status_code == 200

            message = ws.receive_json()
            encoded = json.dumps(message)
            assert message["type"] == "error"
            assert secret not in encoded
            assert "key=***" in encoded
