"""Manual and calibration routes must not touch hardware while a job is running."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import backend.server as server
from scanner.common import load_config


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
        test_client.app.state.hub.active_job = "scan:first"
        yield test_client


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/api/hardware/lights", {"on": True}),
        ("/api/hardware/laser", {"id": 1, "on": True}),
        ("/api/hardware/step", {"deg": 2}),
        ("/api/hardware/zero", None),
        ("/api/hardware/release", None),
        ("/api/turntable/confirm", None),
        ("/api/turntable/apply", {"hspr": 48761.9}),
        ("/api/calibration/1/intrinsics/capture", None),
        ("/api/calibration/1/intrinsics/solve", None),
        ("/api/calibration/1/laser/capture_pose", None),
        ("/api/calibration/1/laser/solve", None),
        ("/api/calibration/1/turntable", None),
    ],
)
def test_manual_route_rejects_active_job(client, path: str, payload) -> None:
    response = client.post(path, json=payload)
    assert response.status_code == 409
    assert response.json()["detail"] == "Busy running 'scan:first'. Wait or stop it first."


def test_all_off_is_allowed_during_job(client) -> None:
    response = client.post("/api/hardware/all-off")
    assert response.status_code == 200


def test_scan_start_does_not_mutate_state_when_busy(client) -> None:
    hub = client.app.state.hub
    hub.scan_control = None
    hub.state["paused_reason"] = "operator"

    response = client.post("/api/scan/start", json={"name": "second", "demo": True})

    assert response.status_code == 409
    assert hub.scan_control is None
    assert hub.state["paused_reason"] == "operator"


def test_failed_job_setup_releases_reservation(client) -> None:
    hub = client.app.state.hub
    hub.active_job = None

    def boom() -> None:
        raise RuntimeError("setup failed")

    with pytest.raises(RuntimeError):
        hub.start_background_job("broken", lambda emitter: None, setup=boom)
    assert hub.active_job is None
