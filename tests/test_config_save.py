"""save_config must never copy config.local.json values into config.json."""

from __future__ import annotations

import json
from pathlib import Path

from scanner.common import load_config, save_config


def _write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def test_save_config_does_not_persist_local_hardware_secrets(tmp_path) -> None:
    path = tmp_path / "config.json"
    _write(
        path,
        {
            "hardware": {"wifi_ssid": "Scanner3D", "halfsteps_per_plate_rev": 1000.0},
            "quiz": {"public_url": ""},
        },
    )
    _write(
        tmp_path / "config.local.json",
        {
            "hardware": {
                "wifi_password": "dummy-wifi-password",
                "api_secret": "dummy-api-secret",
                "halfsteps_per_plate_rev": 2000.0,
            },
            "quiz": {"operator_token": "dummy-operator", "sync_token": "dummy-sync"},
        },
    )

    cfg = load_config(path)
    assert cfg["hardware"]["wifi_password"] == "dummy-wifi-password"
    cfg["hardware"]["wifi_ssid"] = "Changed"
    cfg["hardware"]["halfsteps_per_plate_rev"] = 3000.0
    save_config(cfg, path)

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "wifi_password" not in saved["hardware"]
    assert "api_secret" not in saved["hardware"]
    assert "operator_token" not in saved["quiz"]
    assert "sync_token" not in saved["quiz"]
    assert saved["hardware"]["wifi_ssid"] == "Changed"
    assert saved["hardware"]["halfsteps_per_plate_rev"] == 1000.0


def test_save_config_removes_local_only_key(tmp_path) -> None:
    path = tmp_path / "config.json"
    _write(path, {"hardware": {"wifi_ssid": "Scanner3D"}})
    _write(tmp_path / "config.local.json", {"kiosk": {"exit_pin": "dummy-pin"}})

    cfg = load_config(path)
    assert cfg["kiosk"]["exit_pin"] == "dummy-pin"
    save_config(cfg, path)

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "kiosk" not in saved


def test_save_config_persists_non_local_change(tmp_path) -> None:
    path = tmp_path / "config.json"
    _write(path, {"hardware": {"halfsteps_per_plate_rev": 1000.0}})

    cfg = load_config(path)
    cfg["hardware"]["halfsteps_per_plate_rev"] = 3000.0
    save_config(cfg, path)

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["hardware"]["halfsteps_per_plate_rev"] == 3000.0
