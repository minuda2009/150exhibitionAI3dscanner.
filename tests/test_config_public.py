"""Public /api/config response must contain an explicit non-secret allowlist."""

from __future__ import annotations

from backend.server import public_config

FORBIDDEN_KEYS = {"wifi_password", "api_secret", "operator_token", "sync_token", "exit_pin"}


def _keys(value: object) -> set[str]:
    found: set[str] = set()
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            found.update(str(k) for k in node)
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return found


def _base_cfg() -> dict:
    return {
        "project_name": "Scanner",
        "hardware": {
            "wifi_ssid": "Scanner3D",
            "wifi_password": "test-wifi-password",
            "api_secret": "test-api-secret",
            "controller_ip": "192.168.4.1",
            "cameras": [{"id": 1, "name": "top", "ip": "192.168.4.11"}],
        },
        "server": {"host": "127.0.0.1", "port": 8000, "trusted_ips": ["10.0.0.2"]},
        "quiz": {
            "public_url": "https://quiz.example",
            "operator_token": "test-operator-token",
            "sync_token": "test-sync-token",
        },
        "kiosk": {"exit_pin": "test-pin", "demo_mode_default": False},
    }


def test_public_config_excludes_hardware_secrets_and_exit_pin() -> None:
    public = public_config(_base_cfg())
    keys = _keys(public)
    assert "wifi_password" not in keys
    assert "api_secret" not in keys
    assert "exit_pin" not in keys
    serialized = str(public)
    assert "test-wifi-password" not in serialized
    assert "test-api-secret" not in serialized
    assert "test-pin" not in serialized


def test_public_config_excludes_quiz_tokens() -> None:
    public = public_config(_base_cfg())
    assert "operator_token" not in _keys(public)
    assert "sync_token" not in _keys(public)


def test_public_config_does_not_expose_trusted_ips() -> None:
    public = public_config(_base_cfg())
    assert "trusted_ips" not in _keys(public)


def test_public_config_keeps_safe_display_fields() -> None:
    public = public_config(_base_cfg())
    assert public["project_name"] == "Scanner"
    assert public["hardware"]["wifi_ssid"] == "Scanner3D"
    assert public["hardware"]["cameras"][0]["name"] == "top"
    assert public["quiz"]["public_url"] == "https://quiz.example"
    assert public["kiosk"]["demo_mode_default"] is False
