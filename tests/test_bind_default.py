"""The kiosk backend must not expose control routes on the LAN by default."""

from __future__ import annotations

import json
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config.json"


def test_default_config_binds_loopback() -> None:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    assert cfg["server"]["host"] == "127.0.0.1"
