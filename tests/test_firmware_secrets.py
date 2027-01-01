"""
tests/test_firmware_secrets.py

What it does:
  Static checks for the firmware secret guard, password assertions, hidden AP
  settings, and the complete camera route authorization list.

How to run:
  python -m pytest tests/test_firmware_secrets.py
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTROLLER = ROOT / "firmware" / "controller" / "controller.ino"
CAMERA = ROOT / "firmware" / "camera" / "camera.ino"

CAMERA_ROUTES = {
    "/ping": False,
    "/capture": True,
    "/lock": True,
    "/unlock": True,
}


def test_controller_and_camera_require_secrets_header() -> None:
    for path in (CONTROLLER, CAMERA):
        text = path.read_text(encoding="utf-8")
        assert '#if __has_include("secrets.h")' in text
        assert '#include "secrets.h"' in text
        assert '#elif __has_include("../secrets.h")' in text
        assert '#include "../secrets.h"' in text
        assert "Missing firmware/secrets.h" in text
        assert "static_assert(sizeof(WIFI_PASSWORD) - 1 >= 8" in text
        assert "WIFI_PASSWORD is still CHANGE_ME" in text


def test_firmware_rejects_empty_or_placeholder_api_key() -> None:
    for path in (CONTROLLER, CAMERA):
        text = path.read_text(encoding="utf-8")
        assert "static_assert(sizeof(API_KEY) - 1 > 0" in text
        assert "API_KEY must not be empty" in text
        assert 'sizeof(API_KEY) != sizeof("CHANGE_ME") || !is_change_me(API_KEY)' in text
        assert "API_KEY is still CHANGE_ME" in text


def test_controller_ap_is_hidden_and_limited_to_five_clients() -> None:
    text = CONTROLLER.read_text(encoding="utf-8")
    assert "const int AP_MAX_CLIENTS = 5;" in text
    assert "WiFi.softAP(AP_SSID, WIFI_PASSWORD, AP_CHANNEL, 1, AP_MAX_CLIENTS);" in text
    assert "3 cameras + laptop = 4, 1 spare" in text
    assert "Visitors use mobile data for the quiz" in text


def test_camera_route_list_is_complete() -> None:
    text = CAMERA.read_text(encoding="utf-8")
    registered = set(re.findall(r'server\.on\("([^"]+)"', text))
    assert registered == set(CAMERA_ROUTES)


def test_camera_handlers_require_key_except_ping() -> None:
    text = CAMERA.read_text(encoding="utf-8")
    handlers = {
        "handlePing": False,
        "handleCapture": True,
        "handleLock": True,
        "handleUnlock": True,
    }
    for handler, needs_key in handlers.items():
        start = text.index(f"void {handler}()")
        next_handler = text.find("\nvoid ", start + 1)
        body = text[start : next_handler if next_handler != -1 else len(text)]
        assert ("isAuthorized()" in body) is needs_key, handler
