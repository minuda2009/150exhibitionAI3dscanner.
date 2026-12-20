"""
tests/test_config_secrets.py

What it does:
  Verifies that committed configuration and firmware examples contain only
  placeholders. Real Wi-Fi/API secrets belong in the gitignored local files.

How to run:
  python -m pytest tests/test_config_secrets.py
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_config_json_has_no_secret_values() -> None:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    hardware = cfg["hardware"]
    assert "wifi_password" not in hardware
    assert "api_secret" not in hardware


def test_config_local_example_has_placeholders_only() -> None:
    data = json.loads((ROOT / "config.local.example.json").read_text(encoding="utf-8"))
    assert data["hardware"]["wifi_password"] == "CHANGE_ME"
    assert data["hardware"]["api_secret"] == "CHANGE_ME"


def test_secrets_example_has_placeholders_only() -> None:
    text = (ROOT / "firmware" / "secrets.example.h").read_text(encoding="utf-8")
    assert 'WIFI_PASSWORD "CHANGE_ME"' in text
    assert 'API_KEY "CHANGE_ME"' in text


def test_burned_credentials_are_not_committed() -> None:
    burned = ["scan" + "12345", "tri" + "scan" + "-local-key"]
    paths = [
        ROOT / "README.md",
        ROOT / "AGENT_BRIEF.md",
        ROOT / "config.json",
        ROOT / "firmware" / "controller" / "controller.ino",
        ROOT / "firmware" / "camera" / "camera.ino",
        ROOT / "scanner" / "common.py",
    ]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for value in burned:
            assert value not in text, f"burned credential found in {path}"


def test_readme_documents_hidden_network_windows_steps() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Connect even if this network is not broadcasting" in text
    assert "Hidden network" in text
    assert "config.local.json" in text
    assert "firmware/secrets.h" in text
