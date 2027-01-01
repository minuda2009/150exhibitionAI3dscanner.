"""All-off must reach configured hardware even in Demo mode and must confirm."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import backend.server as server
from scanner.common import HardwareAllOffError, HardwareClient, load_config


def _temp_cfg(tmp_path: Path, *, configured: bool = True, demo: bool = True) -> dict:
    cfg = load_config()
    cfg["paths"]["calib_dir"] = str(tmp_path / "calib")
    cfg["paths"]["scans_dir"] = str(tmp_path / "scans")
    cfg["paths"]["data_dir"] = str(tmp_path / "data")
    cfg["paths"]["sample_ply"] = str(tmp_path / "demo.ply")
    cfg["kiosk"]["demo_mode_default"] = demo
    cfg["server"]["trusted_ips"] = ["127.0.0.1", "testserver", "testclient"]
    cfg["server"]["demo_step_delay_s"] = 0.5
    if configured:
        cfg["hardware"]["wifi_password"] = "test-wifi-password"
        cfg["hardware"]["api_secret"] = "test-api-secret"
    else:
        cfg["hardware"].pop("wifi_password", None)
        cfg["hardware"].pop("api_secret", None)
    return cfg


class FakeHardware:
    calls = 0
    fail = False

    def __init__(self, cfg):
        self.cfg = cfg

    def all_off(self, confirm: bool = False):
        type(self).calls += 1
        assert confirm is True
        if type(self).fail:
            raise HardwareAllOffError("test hardware did not confirm")


@pytest.fixture(autouse=True)
def reset_fake():
    FakeHardware.calls = 0
    FakeHardware.fail = False


def test_all_off_reaches_hardware_when_demo_enabled(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(server, "HardwareClient", FakeHardware)
    app = server.create_app(_temp_cfg(tmp_path, configured=True, demo=True))
    with TestClient(app) as client:
        response = client.post("/api/hardware/all-off")
        assert response.status_code == 200
        assert response.json()["confirmed"] is True
        assert FakeHardware.calls >= 1


def test_all_off_skips_hardware_when_not_configured(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(server, "HardwareClient", FakeHardware)
    app = server.create_app(_temp_cfg(tmp_path, configured=False, demo=True))
    with TestClient(app) as client:
        response = client.post("/api/hardware/all-off")
        assert response.status_code == 200
        assert response.json()["confirmed"] is False
        assert FakeHardware.calls == 0


def test_all_off_reports_error_when_hardware_does_not_confirm(tmp_path, monkeypatch) -> None:
    FakeHardware.fail = True
    monkeypatch.setattr(server, "HardwareClient", FakeHardware)
    app = server.create_app(_temp_cfg(tmp_path, configured=True, demo=True))
    with TestClient(app) as client:
        response = client.post("/api/hardware/all-off")
        assert response.status_code == 503
        assert "test hardware did not confirm" in response.json()["detail"]


def test_stop_scan_calls_all_off_immediately(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(server, "HardwareClient", FakeHardware)
    app = server.create_app(_temp_cfg(tmp_path, configured=True, demo=True))
    with TestClient(app) as client:
        started = client.post("/api/scan/start", json={"name": "stop_test", "demo": True, "quick": True})
        assert started.status_code == 200
        stopped = client.post("/api/scan/stop")
        assert stopped.status_code == 200
        assert stopped.json()["all_off_confirmed"] is True
        assert FakeHardware.calls >= 1


def test_demo_toggle_refused_while_job_runs(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(server, "HardwareClient", FakeHardware)
    app = server.create_app(_temp_cfg(tmp_path, configured=False, demo=True))
    with TestClient(app) as client:
        started = client.post("/api/scan/start", json={"name": "busy_demo", "demo": True, "quick": True})
        assert started.status_code == 200
        refused = client.post("/api/demo?enabled=false")
        assert refused.status_code == 409
        client.post("/api/scan/stop")


def test_all_off_strict_requires_status_confirmation(monkeypatch) -> None:
    cfg = _temp_cfg(Path("/tmp"), configured=True, demo=True)
    client = HardwareClient(cfg)
    calls: list[str] = []

    class FakeSession:
        def get(self, url, timeout=None):
            calls.append(url)
            return SimpleNamespace(status_code=200, text="ok all_off")

    monkeypatch.setattr(client, "session", FakeSession())
    monkeypatch.setattr(
        client,
        "get_status",
        lambda timeout_s=None: SimpleNamespace(
            lasers=(True, False, False), lights_on=False, coils_energized=False
        ),
    )
    with pytest.raises(HardwareAllOffError):
        client.all_off(confirm=True)
    assert calls


def test_electron_requires_all_off_confirmation() -> None:
    source = (Path(__file__).resolve().parent.parent / "electron" / "main.js").read_text(encoding="utf-8")
    assert "payload.ok === true" in source
    assert "All-off not confirmed" in source
