"""Tracked-archive secret scan.

The repository must not ship software bundles that contain live configuration.
These tests inspect every archive that is actually tracked by git; they never
write or print secret values.
"""

from __future__ import annotations

import json
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ARCHIVE_SUFFIXES = (".zip",)
SECRET_KEYS = {"wifi_password", "api_secret", "operator_token", "sync_token", "exit_pin"}


def _tracked_archives() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout
    paths = [ROOT / p.decode("utf-8") for p in out.split(b"\0") if p]
    return [p for p in paths if p.suffix.lower() in ARCHIVE_SUFFIXES and p.is_file()]


def _contains_non_placeholder_secret(value: object) -> bool:
    if value is None:
        return False
    text = str(value).strip()
    return bool(text) and text != "CHANGE_ME"


def _zip_config_secrets(path: Path) -> list[str]:
    found: list[str] = []
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if not name.endswith("config.json"):
                continue
            try:
                data = json.loads(archive.read(name).decode("utf-8"))
            except (KeyError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            stack = [data]
            while stack:
                node = stack.pop()
                if isinstance(node, dict):
                    for key, value in node.items():
                        if key in SECRET_KEYS and _contains_non_placeholder_secret(value):
                            found.append(f"{name}:{key}")
                        stack.append(value)
                elif isinstance(node, list):
                    stack.extend(node)
    return found


def test_no_software_zip_archives_are_tracked() -> None:
    assert _tracked_archives() == []


def test_tracked_archives_have_no_secret_fields() -> None:
    leaks: list[str] = []
    for path in _tracked_archives():
        leaks.extend(f"{path.name}:{item}" for item in _zip_config_secrets(path))
    assert leaks == []
