"""
scanner/common.py

What it does:
  Shared utilities used across all scanner scripts and the FastAPI backend:
  - Loads config.json and ensures calib/ and scans/ folders exist at runtime.
  - Communicates with the ESP32 controller and 3 ESP32-CAMs with retries.
  - Provides geometry, rotation, plane fitting, PLY point-cloud I/O, and
    network diagnostics (hardware reachability + internet interface check).

How to run:
  python -m scanner.common --help

Example commands:
  python -m scanner.common --check-network
  python -m scanner.common --check-hardware
"""

from __future__ import annotations

import argparse
import copy
import json
import logging
import re
import socket
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np
import open3d as o3d
import psutil
import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT_DIR / "config.json"
REAL_HARDWARE_SECRETS_ERROR = (
    "Set wifi_password and api_secret in config.local.json (see README)."
)


class DoorOpenError(RuntimeError):
    """Controller refused a motion/laser command because the door is open."""


class HardwareAllOffError(RuntimeError):
    """The controller did not confirm lasers, lights, and coils are off."""


def has_hardware_secrets(cfg: Dict[str, Any]) -> bool:
    """Return True when config.local.json has non-placeholder hardware secrets."""
    hw = cfg.get("hardware", {})
    for field in ("wifi_password", "api_secret"):
        value = str(hw.get(field) or "").strip()
        if not value or value == "CHANGE_ME":
            return False
    return True


def require_hardware_secrets(cfg: Dict[str, Any]) -> None:
    """Refuse real-hardware use until the local secret file is configured."""
    if not has_hardware_secrets(cfg):
        raise RuntimeError(REAL_HARDWARE_SECRETS_ERROR)


def mask_secrets(text: str, cfg: Optional[Dict[str, Any]] = None) -> str:
    """Replace configured secrets and any key= query value with ***."""
    masked = str(text)
    hw = (cfg or {}).get("hardware", {})
    for field in ("api_secret", "wifi_password"):
        value = str(hw.get(field) or "")
        if not value:
            continue
        masked = masked.replace(value, "***")
        masked = masked.replace(urllib.parse.quote(value, safe=""), "***")
    return re.sub(r"([?&]key=)[^&\s]+", r"\1***", masked)


# =============================================================================
# Config and runtime directories
# =============================================================================
def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> None:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def load_config(config_path: Optional[Path] = None) -> Dict[str, Any]:
    """Load config.json, merge config.local.json when present, and ensure dirs."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    if not path.exists():
        raise FileNotFoundError(
            f"Config file not found at {path}. "
            "Make sure config.json is in the project root folder."
        )
    with path.open("r", encoding="utf-8") as f:
        cfg = json.load(f)
    local_path = path.with_name("config.local.json")
    if local_path.exists():
        with local_path.open("r", encoding="utf-8") as f:
            _deep_merge(cfg, json.load(f))
    ensure_runtime_dirs(cfg)
    return cfg


def resolve_project_path(rel_or_abs: str | Path) -> Path:
    """Resolve relative paths against project root so scripts work from any CWD."""
    p = Path(rel_or_abs)
    return p if p.is_absolute() else (ROOT_DIR / p)


def ensure_runtime_dirs(cfg: Dict[str, Any]) -> Tuple[Path, Path]:
    """Create calib/, scans/, and data/ folders automatically if missing."""
    paths_cfg = cfg.get("paths", {})
    calib_dir = resolve_project_path(paths_cfg.get("calib_dir", "calib"))
    scans_dir = resolve_project_path(paths_cfg.get("scans_dir", "scans"))
    data_dir = resolve_project_path(paths_cfg.get("data_dir", "data"))
    calib_dir.mkdir(parents=True, exist_ok=True)
    scans_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    return calib_dir, scans_dir


def data_file_path(cfg: Dict[str, Any], name: str) -> Path:
    """Return a path inside the private data folder, creating it if needed."""
    data_dir = resolve_project_path(cfg.get("paths", {}).get("data_dir", "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / name


def manual_hspr_correction(hspr_current: float, degrees_short: float) -> float:
    """Correct hspr from one commanded revolution that stopped short (or overshot)."""
    short = float(degrees_short)
    if not -359.0 < short < 359.0:
        raise ValueError("degrees_short must be between -359 and 359.")
    return float(hspr_current) * 360.0 / (360.0 - short)


def _leaf_paths(value: Any, prefix: Tuple[str, ...] = ()) -> List[Tuple[str, ...]]:
    if isinstance(value, dict):
        paths: List[Tuple[str, ...]] = []
        for key, child in value.items():
            paths.extend(_leaf_paths(child, prefix + (str(key),)))
        return paths
    return [prefix]


def _path_exists(value: Any, path: Tuple[str, ...]) -> bool:
    node = value
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return False
        node = node[key]
    return True


def _get_path(value: Any, path: Tuple[str, ...]) -> Any:
    node = value
    for key in path:
        node = node[key]
    return node


def _set_path(value: Dict[str, Any], path: Tuple[str, ...], new_value: Any) -> None:
    node = value
    for key in path[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = {}
            node[key] = child
        node = child
    node[path[-1]] = new_value


def _delete_path(value: Dict[str, Any], path: Tuple[str, ...]) -> None:
    node = value
    parents: List[Tuple[Dict[str, Any], str]] = []
    for key in path[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            return
        parents.append((node, key))
        node = child
    node.pop(path[-1], None)
    for parent, key in reversed(parents):
        child = parent.get(key)
        if isinstance(child, dict) and not child:
            parent.pop(key, None)


def _without_local_overrides(cfg: Dict[str, Any], path: Path) -> Dict[str, Any]:
    """Return a copy with config.local.json leaf values reverted to config.json."""
    local_path = path.with_name("config.local.json")
    if not local_path.exists():
        return copy.deepcopy(cfg)
    local = json.loads(local_path.read_text(encoding="utf-8"))
    base = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    clean = copy.deepcopy(cfg)
    for leaf in _leaf_paths(local):
        if _path_exists(base, leaf):
            _set_path(clean, leaf, copy.deepcopy(_get_path(base, leaf)))
        else:
            _delete_path(clean, leaf)
    return clean


def save_config(cfg: Dict[str, Any], config_path: Optional[Path] = None) -> Path:
    """Write config.json atomically without persisting config.local.json values."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    clean = _without_local_overrides(cfg, path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2)
        f.write("\n")
    tmp.replace(path)
    return path


def get_camera_cfg(cfg: Dict[str, Any], cam_id: int) -> Dict[str, Any]:
    """Return camera settings dictionary for cam_id (1, 2, or 3)."""
    for cam in cfg["hardware"]["cameras"]:
        if int(cam["id"]) == int(cam_id):
            return cam
    raise ValueError(f"Camera ID {cam_id} is not defined in config.json")


def board_params(cfg: Dict[str, Any], cam_id: Optional[int] = None) -> Tuple[int, int, float, float]:
    """
    Checkerboard used for a camera: (inner_cols, inner_rows, square_mm, thickness_mm).
    A camera can override the global board with a "board" block in config.json.
    WHY: the bottom camera only sees through the bearing's ~120 mm centre hole,
    so it needs a smaller board than the top and side cameras.
    """
    cal = cfg["calibration"]
    cols = int(cal["board_cols"])
    rows = int(cal["board_rows"])
    square_mm = float(cal["square_size_mm"])
    thickness_mm = float(cal["board_thickness_mm"])
    if cam_id is not None:
        override = get_camera_cfg(cfg, cam_id).get("board") or {}
        cols = int(override.get("board_cols", cols))
        rows = int(override.get("board_rows", rows))
        square_mm = float(override.get("square_size_mm", square_mm))
        thickness_mm = float(override.get("board_thickness_mm", thickness_mm))
    return cols, rows, square_mm, thickness_mm


def calib_file_path(cfg: Dict[str, Any], cam_id: int) -> Path:
    calib_dir, _ = ensure_runtime_dirs(cfg)
    return calib_dir / f"cam{int(cam_id)}.json"


def load_calib(cfg: Dict[str, Any], cam_id: int) -> Optional[Dict[str, Any]]:
    """Load calib/cam<N>.json if present, or return None without crashing."""
    path = calib_file_path(cfg, cam_id)
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_calib(cfg: Dict[str, Any], cam_id: int, data: Dict[str, Any]) -> Path:
    """Save calib/cam<N>.json cleanly."""
    path = calib_file_path(cfg, cam_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return path


def glare_dir(cfg: Dict[str, Any]) -> Path:
    """Folder for per-camera, per-laser empty-plate glare masks."""
    path = calib_file_path(cfg, 1).parent / "glare"
    path.mkdir(parents=True, exist_ok=True)
    return path


def glare_mask_path(cfg: Dict[str, Any], cam_id: int, laser_id: int) -> Path:
    return glare_dir(cfg) / f"cam{int(cam_id)}_laser{int(laser_id)}.png"


def glare_meta_path(cfg: Dict[str, Any], cam_id: int, laser_id: int) -> Path:
    return glare_dir(cfg) / f"cam{int(cam_id)}_laser{int(laser_id)}.json"


def load_glare_mask(cfg: Dict[str, Any], cam_id: int, laser_id: int) -> Optional[np.ndarray]:
    path = glare_mask_path(cfg, cam_id, laser_id)
    if not path.exists():
        return None
    return cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)


def load_glare_meta(cfg: Dict[str, Any], cam_id: int, laser_id: int) -> Dict[str, Any]:
    path = glare_meta_path(cfg, cam_id, laser_id)
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def glare_mask_is_stale(cfg: Dict[str, Any], cam_id: int, laser_id: int) -> bool:
    """True when calib/cam<N>.json is newer than the saved glare mask."""
    calib_path = calib_file_path(cfg, cam_id)
    if not calib_path.exists():
        return False
    mask_path = glare_mask_path(cfg, cam_id, laser_id)
    if not mask_path.exists():
        return False
    meta = load_glare_meta(cfg, cam_id, laser_id)
    try:
        stamp_ns = int(meta.get("calib_mtime_ns", mask_path.stat().st_mtime_ns))
    except (TypeError, ValueError, OSError):
        stamp_ns = mask_path.stat().st_mtime_ns
    return calib_path.stat().st_mtime_ns > stamp_ns


# =============================================================================
# Event emitter (shared between CLI runs and live FastAPI WebSocket stream)
# =============================================================================
class EventEmitter:
    """Forwards progress/status events to UI callbacks or prints to console."""

    def __init__(
        self,
        callback: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        redact: Optional[Callable[[str], str]] = None,
    ):
        self.callback = callback
        self.redact = redact or (lambda text: text)

    def emit(self, event_type: str, **payload: Any) -> None:
        if event_type in ("log", "error", "progress"):
            payload = {
                key: self.redact(str(value)) if key in ("message", "status", "fix") else value
                for key, value in payload.items()
            }
        if self.callback is not None:
            self.callback(event_type, payload)
        elif event_type in ("log", "error", "progress"):
            msg = payload.get("message") or payload.get("status") or ""
            if event_type == "progress":
                pct = payload.get("percent", 0.0)
                eta = payload.get("eta_s")
                eta_txt = f" (ETA {int(eta)}s)" if eta is not None else ""
                print(f"[{pct:5.1f}%]{eta_txt} {msg}")
            elif event_type == "error":
                print(f"[ERROR] {msg}")
            else:
                print(f"[INFO] {msg}")

    def log(self, message: str, level: str = "info") -> None:
        self.emit("log", message=message, level=level)

    def error(self, message: str, fix: str = "") -> None:
        self.emit("error", message=message, fix=fix)


# =============================================================================
# Hardware HTTP client
# =============================================================================
# Turntable moves are timed from the distance: about 0.2 s per degree plus 3 s.
MOVE_TIMEOUT_PER_DEG_S = 0.2
MOVE_TIMEOUT_BASE_S = 3.0
# The controller rounds to half-steps; this is how close counts as "arrived".
MOVE_DONE_TOL_DEG = 0.15
MAX_MOVE_DEG = 90.0
# Half-step rounding can make an exact 90 deg segment look slightly longer.
MAX_MOVE_TOL_DEG = 0.05

# esp_reset_reason() values from the ESP32 core.
RESET_REASON_NAMES = {
    0: "unknown",
    1: "power-on",
    2: "external pin",
    3: "software",
    4: "panic",
    5: "interrupt watchdog",
    6: "task watchdog",
    7: "other watchdog",
    8: "deep sleep",
    9: "brownout",
    10: "SDIO",
}


class ControllerRestartedError(RuntimeError):
    """The ESP32 controller rebooted in the middle of a scan or calibration."""


class _MoveReplyLost(Exception):
    """A move request was sent but its reply never arrived."""


class _LegacyFirmware(Exception):
    """The controller has no /goto endpoint (old firmware)."""


@dataclass
class ControllerStatus:
    angle_deg: float
    lasers: Tuple[bool, bool, bool]
    lights_on: bool
    halfsteps: Optional[int] = None
    target_deg: Optional[float] = None
    hspr: Optional[float] = None
    boot: Optional[str] = None
    reset_reason: Optional[int] = None
    uptime_ms: Optional[int] = None
    door_open: Optional[bool] = None
    coils_energized: Optional[bool] = None


class HardwareClient:
    """Talks to the ESP32 controller and 3 ESP32-CAMs over Scanner3D Wi-Fi."""

    def __init__(self, cfg: Dict[str, Any]):
        require_hardware_secrets(cfg)
        self.cfg = cfg
        hw = cfg["hardware"]
        self.controller_base = f"http://{hw['controller_ip']}:{hw['controller_port']}"
        self.api_secret = str(hw.get("api_secret", ""))
        self.timeout_s = float(hw["http_timeout_s"])
        self.step_timeout_s = float(hw["step_timeout_s"])
        self.retries = int(hw["capture_retries"])
        self.retry_delay_s = float(hw["retry_delay_s"])
        self.session = requests.Session()
        self._boot_id: Optional[str] = None
        self._legacy_warned = False

    def _redact(self, value: Any) -> str:
        return mask_secrets(str(value), self.cfg)

    def _controller_url(self, path_and_query: str) -> str:
        url = f"{self.controller_base}{path_and_query}"
        if self.api_secret and not path_and_query.startswith("/ping"):
            sep = "&" if "?" in path_and_query else "?"
            url = f"{url}{sep}key={urllib.parse.quote(self.api_secret, safe='')}"
        return url

    def _get_text(self, url: str, timeout_s: Optional[float] = None) -> str:
        t = timeout_s if timeout_s is not None else self.timeout_s
        last_err: Optional[Exception] = None
        for attempt in range(1, self.retries + 1):
            try:
                resp = self.session.get(url, timeout=t)
                resp.raise_for_status()
                return resp.text.strip()
            except Exception as exc:
                last_err = exc
                response = getattr(exc, "response", None)
                status = getattr(response, "status_code", None)
                body = ""
                if response is not None:
                    try:
                        body = response.text.strip()
                    except Exception:
                        body = ""
                if status == 403:
                    raise RuntimeError(
                        "Controller refused the command (403): hardware.api_secret in config.local.json "
                        "does not match API_KEY in firmware/secrets.h. Make them identical and re-flash."
                    ) from exc
                if status == 404:
                    raise RuntimeError(
                        f"Controller does not support this command (404): {self._redact(url)}. "
                        "Re-flash the current controller.ino."
                    ) from exc
                if status == 409 and "door open" in body.lower():
                    raise DoorOpenError(body or "error 409 door open") from exc
                if status in (400, 409):
                    detail = self._redact(body or url)
                    raise RuntimeError(
                        f"Controller rejected the request ({status}): {detail}. "
                        "If the motor coils are energised, release the motor and retry."
                    ) from exc
                if attempt < self.retries:
                    time.sleep(self.retry_delay_s)
        raise RuntimeError(
            f"Request failed after {self.retries} tries: {self._redact(url)} "
            f"({self._redact(last_err)}). "
            "Check that laptop Wi-Fi is connected to Scanner3D (192.168.4.2) and ESP32 power is on."
        )

    def ping_controller(self) -> bool:
        try:
            resp = self.session.get(f"{self.controller_base}/ping", timeout=2.0)
            return resp.status_code == 200 and "pong" in resp.text.lower()
        except Exception:
            return False

    def get_status(self, timeout_s: Optional[float] = None) -> ControllerStatus:
        text = self._get_text(self._controller_url("/status"), timeout_s=timeout_s)
        # Expected format:
        # "angle=12.00 lasers=0,1,0 lights=0 halfsteps=1234 target=12.0000 hspr=57567.4124 boot=1a2b3c4d reset=1 uptime_ms=9999"
        parts = dict(item.split("=", 1) for item in text.split() if "=" in item)
        angle_deg = float(parts.get("angle", "0.0"))
        laser_bits = [x == "1" for x in parts.get("lasers", "0,0,0").split(",")]
        while len(laser_bits) < 3:
            laser_bits.append(False)
        lights_on = parts.get("lights", "0") == "1"
        halfsteps = self._opt_int(parts.get("halfsteps"))
        target_deg = self._opt_float(parts.get("target"))
        hspr = self._opt_float(parts.get("hspr"))
        boot = parts.get("boot") or None
        reset_reason = self._opt_int(parts.get("reset"))
        uptime_ms = self._opt_int(parts.get("uptime_ms"))
        door_raw = parts.get("door_open")
        door_open = None if door_raw is None else door_raw == "1"
        coils_raw = parts.get("coils")
        coils_energized = None if coils_raw is None else coils_raw == "1"
        return ControllerStatus(
            angle_deg=angle_deg,
            lasers=(laser_bits[0], laser_bits[1], laser_bits[2]),
            lights_on=lights_on,
            halfsteps=halfsteps,
            target_deg=target_deg,
            hspr=hspr,
            boot=boot,
            reset_reason=reset_reason,
            uptime_ms=uptime_ms,
            door_open=door_open,
            coils_energized=coils_energized,
        )

    @staticmethod
    def _opt_int(value: Optional[str]) -> Optional[int]:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _opt_float(value: Optional[str]) -> Optional[float]:
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def _angle_from_status(self, status: ControllerStatus) -> float:
        """Exact plate angle from half-steps; never the 2-decimal display angle."""
        if status.halfsteps is not None:
            hspr = status.hspr
            if hspr is None or hspr <= 0.0:
                hspr = float(self.cfg["hardware"].get("halfsteps_per_plate_rev", 0.0) or 0.0)
            if hspr > 0.0:
                return status.halfsteps * 360.0 / hspr
        return status.angle_deg

    def _target_from_status(self, status: ControllerStatus) -> float:
        """The controller's own target keeps small manual steps from drifting."""
        if status.target_deg is not None:
            return status.target_deg
        return self._angle_from_status(status)

    def _check_boot(self, status: ControllerStatus) -> None:
        """Abort as soon as the controller reports a different boot id."""
        if not status.boot:
            return
        if self._boot_id is None:
            self._boot_id = status.boot
            return
        if status.boot == self._boot_id:
            return
        self._boot_id = None
        try:
            self.all_off()
        except Exception:
            pass
        if status.reset_reason is None:
            reason_text = "unknown"
        else:
            reason_name = RESET_REASON_NAMES.get(status.reset_reason, "unknown")
            reason_text = f"{reason_name} ({status.reset_reason})"
        raise ControllerRestartedError(
            "Controller restarted (power dip?). Scan stopped. "
            f"Reset reason: {reason_text}. "
            "Check the 5 V supply, then restart the scan."
        )

    def goto_deg(self, target_deg: float) -> float:
        """Move to an absolute plate angle in degrees (forward only, max 90 per move)."""
        target = float(target_deg)
        if target < 0.0:
            raise ValueError("Turntable target angle must be >= 0 deg.")
        status = self.get_status()
        self._check_boot(status)
        return self._goto(target, status)

    def step_deg(self, delta_deg: float) -> float:
        """Relative move built on the controller's own target, so it cannot drift."""
        status = self.get_status()
        self._check_boot(status)
        target = self._target_from_status(status) + float(delta_deg)
        return self._goto(target, status)

    def _goto(self, target_deg: float, status_before: ControllerStatus) -> float:
        self.set_laser(0, False)
        current_deg = self._angle_from_status(status_before)
        distance = target_deg - current_deg
        if distance > MAX_MOVE_DEG + MAX_MOVE_TOL_DEG:
            raise ValueError(
                f"Refusing a single move of {distance:.1f} deg (max {MAX_MOVE_DEG:.0f} deg)."
            )
        if distance <= MOVE_DONE_TOL_DEG:
            return current_deg

        timeout_s = MOVE_TIMEOUT_BASE_S + MOVE_TIMEOUT_PER_DEG_S * distance
        try:
            return self._send_goto(target_deg, timeout_s)
        except _LegacyFirmware:
            self._warn_legacy_firmware()
            return self._legacy_move(distance, timeout_s)
        except _MoveReplyLost as exc:
            return self._reconcile_lost_move(target_deg, timeout_s, exc)

    def _send_goto(self, target_deg: float, timeout_s: float) -> float:
        url = self._controller_url(f"/goto?deg={target_deg:.4f}")
        try:
            resp = self.session.get(url, timeout=timeout_s)
        except Exception as exc:
            raise _MoveReplyLost(self._redact(exc)) from exc

        if resp.status_code == 404:
            raise _LegacyFirmware()
        if resp.status_code == 403:
            raise RuntimeError(
                "Controller refused the move (403): hardware.api_secret in config.local.json "
                "does not match API_KEY in firmware/secrets.h. Make them identical and re-flash."
            )
        if resp.status_code == 409 and "door open" in resp.text.lower():
            raise DoorOpenError(resp.text.strip() or "error 409 door open")
        if resp.status_code == 400:
            raise RuntimeError(f"Controller rejected the move (400): {self._redact(resp.text.strip())}")
        try:
            resp.raise_for_status()
        except Exception as exc:
            raise _MoveReplyLost(self._redact(exc)) from exc

        try:
            self._parse_done(resp.text.strip())
        except Exception as exc:
            raise _MoveReplyLost(self._redact(exc)) from exc

        # Confirm where the plate actually stopped, and catch a restart before the next frame.
        try:
            status = self.get_status(timeout_s=2.0)
            self._check_boot(status)
            return self._angle_from_status(status)
        except ControllerRestartedError:
            raise
        except Exception:
            return target_deg

    def _reconcile_lost_move(self, target_deg: float, timeout_s: float, cause: Exception) -> float:
        """
        The move may have happened even though the reply was lost. Read the plate
        angle and only repeat the absolute target if it is genuinely still short.
        """
        deadline = time.monotonic() + timeout_s + MOVE_TIMEOUT_BASE_S
        resent = False
        last_angle: Optional[float] = None

        while time.monotonic() < deadline:
            try:
                status = self.get_status(timeout_s=2.0)
            except Exception:
                time.sleep(0.2)
                continue
            self._check_boot(status)
            last_angle = self._angle_from_status(status)
            if last_angle >= target_deg - MOVE_DONE_TOL_DEG:
                return last_angle

            if not resent:
                resent = True
                try:
                    return self._send_goto(target_deg, timeout_s)
                except _MoveReplyLost:
                    deadline = time.monotonic() + timeout_s + MOVE_TIMEOUT_BASE_S
                except _LegacyFirmware:
                    self._warn_legacy_firmware()
                    return self._legacy_move(target_deg - last_angle, timeout_s)
            time.sleep(0.2)

        measured = "unknown" if last_angle is None else f"{last_angle:.2f} deg"
        raise RuntimeError(
            f"Turntable did not reach {target_deg:.2f} deg after a lost reply "
            f"(last measured {measured}, cause: {self._redact(cause)}). "
            "Check the 5 V supply and the O-ring drive, then restart the scan."
        )

    def _legacy_move(self, delta_deg: float, timeout_s: float) -> float:
        """One safe /step attempt for controllers that have not been reflashed yet."""
        status = self.get_status()
        self._check_boot(status)
        before_deg = self._angle_from_status(status)
        url = self._controller_url(f"/step?deg={delta_deg:.4f}")

        try:
            resp = self.session.get(url, timeout=timeout_s)
        except Exception as exc:
            return self._legacy_after_lost_reply(before_deg, delta_deg, url, timeout_s, exc)

        if resp.status_code == 403:
            raise RuntimeError(
                "Controller refused the move (403): hardware.api_secret in config.local.json "
                "does not match API_KEY in firmware/secrets.h."
            )
        if resp.status_code == 400:
            raise RuntimeError(f"Controller rejected the move (400): {self._redact(resp.text.strip())}")
        if resp.status_code != 200:
            raise RuntimeError(
                f"Controller replied {resp.status_code}: {self._redact(resp.text.strip())}"
            )
        return self._parse_done(resp.text.strip())

    def _legacy_after_lost_reply(
        self, before_deg: float, delta_deg: float, url: str, timeout_s: float, cause: Exception
    ) -> float:
        try:
            status = self.get_status()
        except Exception as exc:
            raise RuntimeError(
                f"Lost contact with the controller during a move ({self._redact(cause)})."
            ) from exc
        self._check_boot(status)
        after_deg = self._angle_from_status(status)

        if after_deg >= before_deg + delta_deg - MOVE_DONE_TOL_DEG:
            return after_deg
        if after_deg > before_deg + MOVE_DONE_TOL_DEG:
            raise RuntimeError(
                f"Turntable stopped part-way ({before_deg:.2f} -> {after_deg:.2f} deg). "
                "Check the O-ring drive and restart the scan."
            )
        # Clearly never moved: one retry is safe.
        try:
            resp = self.session.get(url, timeout=timeout_s)
            if resp.status_code != 200:
                raise RuntimeError(
                    f"Controller replied {resp.status_code}: {self._redact(resp.text.strip())}"
                )
            return self._parse_done(resp.text.strip())
        except Exception as exc:
            raise RuntimeError(f"Controller did not move ({self._redact(exc)}).") from exc

    @staticmethod
    def _parse_done(text: str) -> float:
        tokens = text.split()
        if len(tokens) >= 2 and tokens[0] == "done":
            return float(tokens[1])
        raise RuntimeError(f"Unexpected move reply from controller: '{text}'")

    def _warn_legacy_firmware(self) -> None:
        if self._legacy_warned:
            return
        self._legacy_warned = True
        logging.getLogger(__name__).warning(
            "Controller firmware has no /goto endpoint; using the slower /step fallback. "
            "Reflash firmware/controller/controller.ino to make moves idempotent."
        )

    def set_laser(self, laser_id: int, on: bool) -> None:
        laser_id = int(laser_id)
        if laser_id == 0 and on:
            raise ValueError("Laser id 0 is all-off only.")
        if laser_id < 0 or laser_id > 3:
            raise ValueError("Laser id must be 0..3.")
        on_int = 1 if on else 0
        self._get_text(self._controller_url(f"/laser?id={laser_id}&on={on_int}"))

    def set_lights(self, on: bool) -> None:
        on_int = 1 if on else 0
        self._get_text(self._controller_url(f"/lights?on={on_int}"))

    def zero_plate(self) -> float:
        self.set_laser(0, False)
        self._get_text(self._controller_url("/zero"))
        # Remember the boot id here: a restart later in the scan is then detectable.
        status = self.get_status()
        self._boot_id = status.boot
        return self._angle_from_status(status)

    def set_hspr(self, hspr: float) -> None:
        """Send the measured half-steps-per-plate-revolution to the controller."""
        value = float(hspr)
        if not 1000.0 <= value <= 200000.0:
            raise ValueError(f"hspr must be between 1000 and 200000, got {value}.")
        text = self._get_text(self._controller_url(f"/config?hspr={value:.4f}"))
        if not text.startswith("ok config"):
            raise RuntimeError(f"Controller did not accept the turntable scale: {text}")

    def configure_turntable(self, hspr: float) -> None:
        """Release, set the scale and re-zero: /config is refused while coils are live."""
        self.release_motor()
        self.set_hspr(hspr)
        self.zero_plate()

    def release_motor(self) -> None:
        self.set_laser(0, False)
        self._get_text(self._controller_url("/release"))

    def all_off(self, confirm: bool = False) -> None:
        """Switch all lasers/lights off and release coils.

        confirm=True is the safety-critical path used by stop/exit: it requires
        a successful /all_off reply and reads /status back before returning.
        """
        try:
            resp = self.session.get(self._controller_url("/all_off"), timeout=1.5)
        except Exception as exc:
            if confirm:
                raise HardwareAllOffError(
                    f"All-off request failed: {self._redact(exc)}"
                ) from exc
            resp = None
        if confirm:
            if resp is None or resp.status_code != 200 or "ok all_off" not in resp.text.lower():
                raise HardwareAllOffError("Controller did not acknowledge all-off.")
            try:
                status = self.get_status(timeout_s=1.5)
            except Exception as exc:
                raise HardwareAllOffError(
                    f"All-off status read failed: {self._redact(exc)}"
                ) from exc
            if any(status.lasers) or status.lights_on or status.coils_energized is not False:
                raise HardwareAllOffError("Controller did not confirm lasers, lights, and coils off.")
            return
        if resp is not None:
            return
        for fn in (
            lambda: self.set_laser(0, False),
            lambda: self.set_lights(False),
            lambda: self.release_motor(),
        ):
            try:
                fn()
            except Exception:
                pass

    def _cam_base(self, cam_id: int) -> str:
        cam = get_camera_cfg(self.cfg, cam_id)
        return f"http://{cam['ip']}"

    def _cam_url(self, cam_id: int, path: str) -> str:
        url = f"{self._cam_base(cam_id)}{path}"
        if self.api_secret and not path.startswith("/ping"):
            sep = "&" if "?" in path else "?"
            url = f"{url}{sep}key={urllib.parse.quote(self.api_secret, safe='')}"
        return url

    def ping_camera(self, cam_id: int) -> bool:
        try:
            resp = self.session.get(self._cam_url(cam_id, "/ping"), timeout=2.0)
            return resp.status_code == 200 and "pong" in resp.text.lower()
        except Exception:
            return False

    def lock_camera(self, cam_id: int) -> None:
        self._get_text(self._cam_url(cam_id, "/lock"))

    def unlock_camera(self, cam_id: int) -> None:
        self._get_text(self._cam_url(cam_id, "/unlock"))

    def capture_jpeg(self, cam_id: int) -> bytes:
        url = self._cam_url(cam_id, "/capture")
        last_err: Optional[Exception] = None
        for attempt in range(1, self.retries + 1):
            try:
                resp = self.session.get(url, timeout=self.timeout_s)
                resp.raise_for_status()
                data = resp.content
                if len(data) < 1000:
                    raise ValueError(f"JPEG too small ({len(data)} bytes)")
                return data
            except Exception as exc:
                last_err = exc
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status == 403:
                    raise RuntimeError(
                        "Controller refused the command (403): hardware.api_secret in config.local.json "
                        "does not match API_KEY in firmware/secrets.h. Make them identical and re-flash."
                    ) from exc
                if status == 400:
                    raise RuntimeError(
                        f"Controller rejected the request (400): {self._redact(url)}"
                    ) from exc
                if attempt < self.retries:
                    time.sleep(self.retry_delay_s)
        raise RuntimeError(
            f"Camera {cam_id} capture failed after {self.retries} tries "
            f"({self._redact(last_err)}). "
            f"Check power and Wi-Fi signal on cam{cam_id} ({self._cam_base(cam_id)})."
        )

    def check_health(self) -> Dict[str, Any]:
        ctrl_ok = self.ping_controller()
        cams: Dict[str, bool] = {}
        for cam in self.cfg["hardware"]["cameras"]:
            cid = int(cam["id"])
            cams[str(cid)] = self.ping_camera(cid)
        return {"controller": ctrl_ok, "cameras": cams}


# =============================================================================
# Network diagnostics (Scanner3D Wi-Fi + Ethernet/Tethering Internet)
# =============================================================================
def check_internet_reachable(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Check if internet works and identify which network adapter carries it."""
    srv = cfg.get("server", {})
    host = str(srv.get("internet_check_host", "1.1.1.1"))
    port = int(srv.get("internet_check_port", 443))
    timeout_s = float(srv.get("internet_check_timeout_s", 2.5))

    reachable = False
    outbound_ip: Optional[str] = None
    adapter_name: Optional[str] = None
    error_msg: Optional[str] = None

    try:
        with socket.create_connection((host, port), timeout=timeout_s) as sock:
            outbound_ip = sock.getsockname()[0]
            reachable = True
    except Exception as exc:
        error_msg = str(exc)

    if outbound_ip:
        for iface, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                if addr.family == socket.AF_INET and addr.address == outbound_ip:
                    adapter_name = iface
                    break
            if adapter_name:
                break

    return {
        "reachable": reachable,
        "outbound_ip": outbound_ip,
        "adapter": adapter_name,
        "error": error_msg,
    }


def get_local_ipv4_addresses() -> List[Dict[str, str]]:
    """Return active non-loopback IPv4 addresses so QR/visitor URLs use the right IP."""
    results: List[Dict[str, str]] = []
    for iface, addrs in psutil.net_if_addrs().items():
        for addr in addrs:
            if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                results.append({"adapter": iface, "ip": addr.address})
    return results


# =============================================================================
# Geometry & 3D math helpers (all units: mm and degrees)
# =============================================================================
def rotation_matrix_z(angle_deg: float) -> np.ndarray:
    """Return 3x3 rotation matrix around Z axis (right-hand rule, degrees)."""
    rad = np.deg2rad(angle_deg)
    c, s = float(np.cos(rad)), float(np.sin(rad))
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def fit_plane_svd(points_mm: np.ndarray) -> Tuple[np.ndarray, np.ndarray, float]:
    """
    Fit plane n . (x - p0) = 0 to Nx3 points using SVD.
    Returns (centroid_mm, unit_normal, rms_error_mm).
    """
    if points_mm.shape[0] < 3:
        raise ValueError("Need at least 3 points to fit a plane.")
    centroid_mm = np.mean(points_mm, axis=0)
    centered = points_mm - centroid_mm
    _, _, vt = np.linalg.svd(centered, full_matrices=False)
    normal = vt[-1]
    normal = normal / np.linalg.norm(normal)
    signed_dists_mm = centered @ normal
    rms_mm = float(np.sqrt(np.mean(signed_dists_mm ** 2)))
    return centroid_mm, normal, rms_mm


def intersect_rays_with_plane(
    ray_origins_mm: np.ndarray,
    ray_dirs: np.ndarray,
    plane_point_mm: np.ndarray,
    plane_normal: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Intersect rays P(t) = origin + t * dir with plane (X - p0) . n = 0.
    Returns (points_mm, valid_mask) keeping forward intersections (t > 0).
    """
    denom = ray_dirs @ plane_normal
    valid = np.abs(denom) > 1e-6
    t = np.zeros(ray_dirs.shape[0], dtype=np.float64)
    diff = plane_point_mm - ray_origins_mm
    num = diff @ plane_normal
    t[valid] = num[valid] / denom[valid]
    valid = valid & (t > 10.0) & (t < 3000.0)
    points_mm = ray_origins_mm[valid] + t[valid, None] * ray_dirs[valid]
    return points_mm, valid


def pixels_to_camera_rays(
    pixels_xy: np.ndarray,
    k_mat: np.ndarray,
    dist_coeffs: np.ndarray,
) -> np.ndarray:
    """
    Convert Nx2 pixel coordinates to Nx3 unit direction vectors in camera frame.
    Uses cv2.undistortPoints so lens distortion is removed accurately.
    """
    if pixels_xy.shape[0] == 0:
        return np.empty((0, 3), dtype=np.float64)
    pts = pixels_xy.reshape(-1, 1, 2).astype(np.float64)
    undist = cv2.undistortPoints(pts, k_mat, dist_coeffs, P=None).reshape(-1, 2)
    rays = np.column_stack([undist[:, 0], undist[:, 1], np.ones(undist.shape[0])])
    norms = np.linalg.norm(rays, axis=1, keepdims=True)
    return rays / np.maximum(norms, 1e-12)


# =============================================================================
# PLY point cloud helpers (mm)
# =============================================================================
def save_ply_points(
    path: Path,
    points_mm: np.ndarray,
    colors_rgb: Optional[np.ndarray] = None,
) -> Path:
    """Save Nx3 points (mm) and optional Nx3 uint8/0..255 RGB colors to PLY."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pcd = o3d.geometry.PointCloud()
    if points_mm.shape[0] > 0:
        pcd.points = o3d.utility.Vector3dVector(points_mm.astype(np.float64))
        if colors_rgb is not None and colors_rgb.shape[0] == points_mm.shape[0]:
            c = colors_rgb.astype(np.float64)
            if c.max() > 1.0:
                c = c / 255.0
            pcd.colors = o3d.utility.Vector3dVector(np.clip(c, 0.0, 1.0))
    o3d.io.write_point_cloud(str(path), pcd, write_ascii=False)
    return path


def load_ply_points(path: Path) -> Tuple[np.ndarray, Optional[np.ndarray]]:
    """Load Nx3 points (mm) and optional Nx3 float 0..1 RGB colors from PLY."""
    if not path.exists():
        raise FileNotFoundError(f"Point cloud file not found: {path}")
    pcd = o3d.io.read_point_cloud(str(path))
    pts = np.asarray(pcd.points, dtype=np.float64)
    cols = np.asarray(pcd.colors, dtype=np.float64) if pcd.has_colors() else None
    return pts, cols


# =============================================================================
# CLI diagnostics
# =============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Shared scanner configuration, network, and hardware checks."
    )
    parser.add_argument("--check-hardware", action="store_true", help="Ping controller and all 3 cameras.")
    parser.add_argument("--check-network", action="store_true", help="Check hardware + internet connectivity.")
    args = parser.parse_args()

    cfg = load_config()
    if args.check_hardware or args.check_network:
        client = HardwareClient(cfg)
        health = client.check_health()
        print("Hardware health:", json.dumps(health, indent=2))
    if args.check_network:
        net = check_internet_reachable(cfg)
        print("Internet check:", json.dumps(net, indent=2))
        print("Local IPv4 adapters:", json.dumps(get_local_ipv4_addresses(), indent=2))
    if not (args.check_hardware or args.check_network):
        parser.print_help()


if __name__ == "__main__":
    main()
