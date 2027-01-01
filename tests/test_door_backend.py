"""
tests/test_door_backend.py

What it does:
  Checks the demo virtual door, door-pause behavior, and the resume guard when
  the motor was released during a door pause.

How to run:
  python -m pytest tests/test_door_backend.py
"""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

import backend.server as server
from scanner.common import load_config


def _temp_cfg(tmp_path: Path) -> dict:
    cfg = load_config()
    cfg["paths"]["calib_dir"] = str(tmp_path / "calib")
    cfg["paths"]["scans_dir"] = str(tmp_path / "scans")
    cfg["paths"]["data_dir"] = str(tmp_path / "data")
    cfg["paths"]["sample_ply"] = str(tmp_path / "demo.ply")
    cfg["kiosk"]["demo_mode_default"] = True
    cfg["server"]["trusted_ips"] = ["127.0.0.1", "testserver", "testclient"]
    cfg["server"]["demo_step_delay_s"] = 0.01
    return cfg


def _wait_for(client: TestClient, predicate, timeout_s: float = 5.0) -> dict:
    deadline = time.time() + timeout_s
    state: dict = {}
    while time.time() < deadline:
        state = client.get("/api/health").json()["state"]
        if predicate(state):
            return state
        time.sleep(0.02)
    return state


def test_demo_door_defaults_shut_and_toggles(tmp_path: Path) -> None:
    app = server.create_app(_temp_cfg(tmp_path))
    with TestClient(app) as client:
        assert client.get("/api/health").json()["door_open"] is False

        toggled = client.post("/api/demo?enabled=true&door_open=true")
        assert toggled.status_code == 200
        assert toggled.json()["door_open"] is True
        assert client.get("/api/health").json()["door_open"] is True


def test_door_pause_does_not_release_motor(tmp_path: Path) -> None:
    app = server.create_app(_temp_cfg(tmp_path))
    with TestClient(app) as client:
        client.post("/api/demo?enabled=true&door_open=true")
        started = client.post(
            "/api/scan/start",
            json={"name": "door_pause", "demo": True, "quick": True},
        )
        assert started.status_code == 200

        state = _wait_for(client, lambda s: s.get("paused_reason") == "door")
        assert state.get("paused_reason") == "door"

        health = client.get("/api/health").json()
        assert health["door_open"] is True
        assert health["coils_energized"] is True
        client.post("/api/scan/stop")


def test_resume_refused_after_motor_release(tmp_path: Path) -> None:
    app = server.create_app(_temp_cfg(tmp_path))
    with TestClient(app) as client:
        client.post("/api/demo?enabled=true&door_open=true")
        client.post(
            "/api/scan/start",
            json={"name": "door_lost", "demo": True, "quick": True},
        )
        _wait_for(client, lambda s: s.get("paused_reason") == "door")

        client.post("/api/demo?enabled=true&door_open=false")
        assert client.post("/api/hardware/release").status_code == 409
        client.app.state.hub.state["demo_motor_released"] = True
        resumed = client.post("/api/scan/pause")
        assert resumed.status_code == 409
        assert resumed.json()["detail"] == "Plate position lost. Stop and start a new scan."
        client.post("/api/scan/stop")


def test_door_close_does_not_resume_scan(tmp_path: Path) -> None:
    app = server.create_app(_temp_cfg(tmp_path))
    with TestClient(app) as client:
        client.post("/api/demo?enabled=true&door_open=true")
        client.post(
            "/api/scan/start",
            json={"name": "door_hold", "demo": True, "quick": True},
        )
        _wait_for(client, lambda s: s.get("paused_reason") == "door")

        client.post("/api/demo?enabled=true&door_open=false")
        time.sleep(0.1)
        state = client.get("/api/health").json()["state"]
        assert state.get("paused_reason") == "door"

        resumed = client.post("/api/scan/pause")
        assert resumed.status_code == 200
        assert resumed.json()["paused"] is False
        client.post("/api/scan/stop")
