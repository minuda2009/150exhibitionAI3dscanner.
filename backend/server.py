"""
backend/server.py

What it does:
  Runs the FastAPI + WebSocket backend on 127.0.0.1:8000 for local Electron
  kiosk windows. Set server.host to 0.0.0.0 to serve remote visitor/quiz devices:
    - Hardware health, network checks (Scanner3D vs internet adapter), CPU/RAM.
    - Live scan control (Start / Pause / Stop) + full Demo Mode using sample .ply.
    - Interactive Calibration Wizard API (intrinsics, turntable, laser).
    - Processing jobs: Mask -> Laser scan -> Keyframes -> Auto HF AI (or offline
      laser-only fallback + Retry AI) -> Manual AI mesh import -> Merge.
    - Local static routes for /operator, /visitor, /quiz, /scans, and local
      Three.js from node_modules/three (no CDN).

How to run:
  python -m backend.server --help

Example commands:
  python -m backend.server
  python -m backend.server --port 8000
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import re
import shutil
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import cv2
import numpy as np
import psutil
import trimesh
import uvicorn
from fastapi import FastAPI, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.quiz_cloud import QuizCloudError, client_from_config, cloud_settings, public_draw
from backend.quiz_data import QuizStore
from backend.quiz_sync import QuizSyncCache, QuizSyncService, RedeemQueue, RedeemQueueConflict
from backend.quiz_time import COLOMBO
from scanner.calibrate import (
    calibrate_intrinsics,
    calibrate_laser,
    calibrate_turntable,
    capture_turntable_sweep,
    find_checkerboard_corners,
)
from scanner.capture import ScanControl, run_capture
from scanner.common import (
    DoorOpenError,
    HardwareAllOffError,
    board_params,
    ROOT_DIR,
    EventEmitter,
    HardwareClient,
    check_internet_reachable,
    has_hardware_secrets,
    data_file_path,
    ensure_runtime_dirs,
    get_camera_cfg,
    get_local_ipv4_addresses,
    load_calib,
    load_config,
    load_ply_points,
    manual_hspr_correction,
    mask_secrets,
    resolve_project_path,
    save_calib,
    save_config,
    save_ply_points,
)
from scanner.laser_scan import run_laser_scan
from scanner.mask import generate_masks
from scanner.measure import measure_model
from scanner.merge import build_laser_only_result, merge_ai_with_laser
from scanner.pick_keyframes import pick_keyframes


# =============================================================================
# Request models
# =============================================================================
class ScanStartRequest(BaseModel):
    name: Optional[str] = None
    quick: bool = False
    capture_dark: bool = True
    demo: bool = False


class HardwareToggleRequest(BaseModel):
    on: bool
    id: int = 0


class StepRequest(BaseModel):
    deg: float = 2.0


class TurntableApplyRequest(BaseModel):
    hspr: float
    measured: bool = True


class TurntableManualRequest(BaseModel):
    degrees_short: float


class QuizSubmitRequest(BaseModel):
    nickname: str
    answers: List[int]  # -1 = ran out of time
    question_ids: Optional[List[int]] = None  # the random round the phone was given


class QuizDrawRequest(BaseModel):
    hour: Optional[str] = None


class QuizRedrawRequest(BaseModel):
    hour: str
    reason: Optional[str] = None


class QuizClaimVerifyRequest(BaseModel):
    code: str


class QuizClaimRedeemRequest(BaseModel):
    code: str
    idempotency_key: str
    redeemed_at: Optional[str] = None


# =============================================================================
# Sample / Demo helpers
# =============================================================================
def _ensure_demo_sample_ply(sample_path: Path) -> Path:
    """Create a synthetic 50 mm test cube PLY (< 2 MB) if sample file is missing."""
    if sample_path.exists():
        return sample_path
    sample_path.parent.mkdir(parents=True, exist_ok=True)
    # 50x50x50 mm cube resting on z=0..50 mm, centered at x=0, y=0
    pts: List[np.ndarray] = []
    cols: List[np.ndarray] = []
    grid = np.linspace(-25.0, 25.0, 22)
    z_grid = np.linspace(0.0, 50.0, 22)
    g1, g2 = np.meshgrid(grid, grid)
    gz_x, gz_z = np.meshgrid(grid, z_grid)

    # Top face (cam 1 blue)
    top = np.column_stack([g1.ravel(), g2.ravel(), np.full(g1.size, 50.0)])
    pts.append(top)
    cols.append(np.tile([86, 176, 255], (top.shape[0], 1)))

    # Four vertical side walls (cam 2 green)
    for sign in (-25.0, 25.0):
        w1 = np.column_stack([gz_x.ravel(), np.full(gz_x.size, sign), gz_z.ravel()])
        w2 = np.column_stack([np.full(gz_x.size, sign), gz_x.ravel(), gz_z.ravel()])
        pts.extend([w1, w2])
        cols.extend([np.tile([96, 224, 150], (w1.shape[0], 1)), np.tile([96, 224, 150], (w2.shape[0], 1))])

    # Bottom face (cam 3 amber)
    bot = np.column_stack([g1.ravel(), g2.ravel(), np.full(g1.size, 0.2)])
    pts.append(bot)
    cols.append(np.tile([255, 192, 86], (bot.shape[0], 1)))

    save_ply_points(sample_path, np.vstack(pts), np.vstack(cols))
    return sample_path


def _ensure_demo_scan_outputs(cfg: Dict[str, Any], sample_ply: Path) -> Tuple[str, Dict[str, Any]]:
    """Populate scans/demo_cube/ with PLY + STL files so Visitor result view works offline."""
    _, scans_dir = ensure_runtime_dirs(cfg)
    demo_dir = scans_dir / "demo_cube"
    demo_dir.mkdir(parents=True, exist_ok=True)

    laser_dst = demo_dir / "laser_all.ply"
    shutil.copy2(sample_ply, laser_dst)

    pts, _ = load_ply_points(sample_ply)
    mins = np.min(pts, axis=0)
    maxs = np.max(pts, axis=0)
    extents = np.maximum(maxs - mins, 1.0)
    center = (mins + maxs) / 2.0

    # Combined true-size STL/PLY
    box_final = trimesh.creation.box(extents=extents)
    box_final.apply_translation(center)
    final_stl = demo_dir / "final.stl"
    final_ply = demo_dir / "final.ply"
    box_final.export(str(final_stl))
    box_final.export(str(final_ply))

    # AI-only unscaled comparison (~61 mm as described in project brief)
    box_ai = trimesh.creation.box(extents=extents * 1.22)
    box_ai.export(str(demo_dir / "ai_only.ply"))

    summary = {
        "scan_name": "demo_cube",
        "ai_used": True,
        "laser_size_mm": [round(float(v), 2) for v in extents],
        "final_size_mm": [round(float(v), 2) for v in extents],
        "ai_only_size_mm": [round(float(v * 1.22), 2) for v in extents],
        "icp_fitness": 0.992,
        "fit_error_mm": 0.42,
        "final_stl": str(final_stl),
        "final_ply": str(final_ply),
    }
    with (demo_dir / "result.json").open("w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    return "demo_cube", summary


# =============================================================================
# Automatic Hugging Face Space AI runner (with offline/busy fallback)
# =============================================================================
def _pick_sharpest_lit_side_keyframe(pngs: List[Path], emitter: EventEmitter) -> Path:
    """
    Pick the sharpest, well-lit masked side keyframe (highest Laplacian variance
    inside the non-white object mask) rather than blindly taking the first image.
    """
    side_pngs = [p for p in pngs if "_cam2_" in p.name or "cam2" in p.name]
    candidates = side_pngs if side_pngs else pngs

    best_path = candidates[0]
    best_score = -1.0
    best_lap = 0.0
    best_luma = 0.0

    for p in candidates:
        img = cv2.imread(str(p))
        if img is None:
            continue
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        # keyframes are composited on pure white (255,255,255)
        fg = np.any(img < 248, axis=2)
        if not np.any(fg):
            fg = np.ones(gray.shape, dtype=bool)

        lap = cv2.Laplacian(gray, cv2.CV_64F)
        lap_var = float(np.var(lap[fg]))
        mean_luma = float(np.mean(gray[fg]))

        # Penalize severely under-exposed (< 35) or blown-out (> 242) frames
        lighting_factor = 1.0
        if mean_luma < 35.0:
            lighting_factor = max(0.1, mean_luma / 35.0)
        elif mean_luma > 242.0:
            lighting_factor = 0.25

        score = lap_var * lighting_factor
        if score > best_score:
            best_score = score
            best_path = p
            best_lap = lap_var
            best_luma = mean_luma

    emitter.log(
        f"Selected sharpest lit side keyframe: {best_path.name} "
        f"(Laplacian var={best_lap:.1f}, mean luma={best_luma:.1f})"
    )
    return best_path


def run_huggingface_ai(
    cfg: Dict[str, Any],
    scan_name: str,
    emitter: EventEmitter,
) -> Path:
    """
    Send sharpest lit masked side keyframe to Hugging Face Space (TRELLIS or TripoSR)
    via gradio_client and return downloaded mesh path inside scans/<name>/.
    """
    _, scans_dir = ensure_runtime_dirs(cfg)
    scan_dir = scans_dir / scan_name
    kf_dir = scan_dir / "keyframes"
    pngs = sorted(kf_dir.glob("*.png")) if kf_dir.exists() else []
    if not pngs:
        pngs, _ = pick_keyframes(cfg, scan_name, emitter=emitter)
    if not pngs:
        raise RuntimeError("No keyframe PNGs available for AI generation.")

    primary_img = _pick_sharpest_lit_side_keyframe(pngs, emitter)

    net = check_internet_reachable(cfg)
    if not net["reachable"]:
        raise ConnectionError(
            "No internet connection detected. Connect Ethernet or USB phone tethering to use cloud AI."
        )

    try:
        from gradio_client import Client, handle_file
    except ImportError as exc:
        raise RuntimeError("gradio_client is not installed. Run setup.bat.") from exc

    proc_cfg = cfg["processing"]
    spaces_to_try = [
        str(proc_cfg.get("ai_space_id", "JeffreyXiang/TRELLIS")),
        str(proc_cfg.get("ai_fallback_space_id", "stabilityai/TripoSR")),
    ]

    last_err: Optional[Exception] = None
    for space_id in spaces_to_try:
        try:
            emitter.log(f"Connecting to Hugging Face Space '{space_id}'...")
            client = Client(space_id)
            api_info = client.view_api(all_endpoints=True, print_info=False, return_format="dict")
            named = api_info.get("named_endpoints", {})

            # Pick a matching 3D generation endpoint cleanly across Space updates
            result = None
            if "TripoSR" in space_id:
                for ep in ("/run", "/generate", "/predict"):
                    if ep in named:
                        result = client.predict(handle_file(str(primary_img)), api_name=ep)
                        break
                if result is None:
                    result = client.predict(handle_file(str(primary_img)), fn_index=0)
            else:
                # TRELLIS or generic image-to-3D space
                for ep in ("/image_to_3d", "/generate_and_extract_glb", "/run", "/predict"):
                    if ep in named:
                        result = client.predict(handle_file(str(primary_img)), api_name=ep)
                        break
                if result is None:
                    result = client.predict(handle_file(str(primary_img)), fn_index=0)

            mesh_src = _extract_mesh_path_from_gradio_result(result)
            if mesh_src is None or not mesh_src.exists():
                raise RuntimeError(f"Space '{space_id}' did not return a 3D mesh file ({result}).")

            dst = scan_dir / f"ai_mesh{mesh_src.suffix.lower()}"
            shutil.copy2(mesh_src, dst)
            emitter.log(f"AI mesh downloaded from {space_id}: {dst.name}")
            return dst
        except Exception as exc:
            last_err = exc
            emitter.log(f"Space '{space_id}' failed: {exc}", level="warn")

    raise RuntimeError(f"All Hugging Face AI spaces failed ({last_err})")


def _extract_mesh_path_from_gradio_result(res: Any) -> Optional[Path]:
    exts = (".glb", ".obj", ".stl", ".ply")
    if isinstance(res, str):
        p = Path(res)
        if p.suffix.lower() in exts and p.exists():
            return p
    elif isinstance(res, dict):
        for v in res.values():
            found = _extract_mesh_path_from_gradio_result(v)
            if found is not None:
                return found
    elif isinstance(res, (list, tuple)):
        for item in res:
            found = _extract_mesh_path_from_gradio_result(item)
            if found is not None:
                return found
    return None


# =============================================================================
# Application state + WebSocket hub
# =============================================================================
class ScannerHub:
    """Central runtime coordinator shared by HTTP routes and WebSocket stream."""

    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg
        _, scans_dir = ensure_runtime_dirs(cfg)
        self.quiz = QuizStore(
            scans_dir / "quiz_leaderboard.json",
            win_score=cfg["kiosk"].get("quiz_win_score"),
            question_count=int(cfg["kiosk"].get("quiz_question_count", 8)),
            seconds_per_question=int(cfg["kiosk"].get("quiz_seconds_per_question", 20)),
        )
        self.clients: Set[WebSocket] = set()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.job_lock = threading.Lock()
        self.active_job: Optional[str] = None
        self.scan_control: Optional[ScanControl] = None
        self.last_turn: Optional[Dict[str, Any]] = None
        self.quiz_draw: Optional[Dict[str, Any]] = self._load_quiz_draw()

        # Calibration staging buckets per camera
        self.calib_intrinsics_files: Dict[int, List[Path]] = {1: [], 2: [], 3: []}
        self.calib_laser_pairs: Dict[int, List[Tuple[Path, Optional[Path]]]] = {1: [], 2: [], 3: []}

        self.state: Dict[str, Any] = {
            "mode": "idle",  # idle | scanning | processing | result
            "demo_mode": bool(cfg["kiosk"].get("demo_mode_default", False)),
            "angle_deg": 0.0,
            "active_laser": 0,
            "lights_on": False,
            "progress": 0.0,
            "eta_s": 0.0,
            "status_text": "Ready",
            "current_scan": None,
            "active_result": None,
            "door_open": False,
            "paused_reason": None,
            "demo_door_open": False,
            "demo_motor_released": False,
            "logs": [],
        }

    def _quiz_draw_path(self) -> Path:
        return data_file_path(self.cfg, "quiz_cloud_cache.json")

    def _load_quiz_draw(self) -> Optional[Dict[str, Any]]:
        try:
            cached = json.loads(self._quiz_draw_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return public_draw(cached.get("draw") if isinstance(cached, dict) else None)

    def _save_quiz_draw(self) -> None:
        path = self._quiz_draw_path()
        tmp = path.with_suffix(path.suffix + ".tmp")
        payload = {"draw": self.quiz_draw, "server_time": _now_iso()}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def mark_claim_redeemed(self, hour: str, redeemed_at: Optional[str]) -> None:
        if self.quiz_draw and self.quiz_draw.get("hour") == hour:
            self.quiz_draw = {**self.quiz_draw, "claim_redeemed_at": redeemed_at or _now_iso()}
            self._save_quiz_draw()

    def emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        # Update snapshot state
        if event_type == "angle":
            self.state["angle_deg"] = float(payload.get("angle_deg", self.state["angle_deg"]))
        elif event_type == "laser":
            self.state["active_laser"] = int(payload.get("active_laser", 0))
        elif event_type == "lights":
            self.state["lights_on"] = bool(payload.get("on", False))
        elif event_type == "progress":
            self.state["progress"] = float(payload.get("percent", 0.0))
            if "eta_s" in payload:
                self.state["eta_s"] = float(payload["eta_s"])
            if "message" in payload:
                self.state["status_text"] = str(payload["message"])
        elif event_type == "state":
            self.state.update(payload)
        elif event_type == "quiz_draw":
            draw = public_draw(payload.get("draw"))
            if draw is not None:
                self.quiz_draw = draw
                self._save_quiz_draw()
                payload = {**payload, "draw": draw}
        elif event_type in ("log", "error"):
            message = mask_secrets(str(payload.get("message", "")), self.cfg)
            fix = mask_secrets(str(payload.get("fix", "")), self.cfg)
            entry = {
                "time": datetime.now().strftime("%H:%M:%S"),
                "type": event_type,
                "message": message,
                "fix": fix,
                "level": payload.get("level", "error" if event_type == "error" else "info"),
            }
            payload = {**payload, "message": message, "fix": fix}
            logs = self.state["logs"]
            logs.append(entry)
            if len(logs) > 120:
                del logs[: len(logs) - 120]

        msg = json.dumps({"type": event_type, **payload})
        if self.loop is not None and self.clients:
            asyncio.run_coroutine_threadsafe(self._broadcast(msg), self.loop)

    async def _broadcast(self, text: str) -> None:
        dead: List[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    def make_emitter(self) -> EventEmitter:
        return EventEmitter(
            callback=self.emit,
            redact=lambda text: mask_secrets(text, self.cfg),
        )

    @staticmethod
    def _busy_error(active_job: str) -> HTTPException:
        return HTTPException(
            status_code=409,
            detail=f"Busy running '{active_job}'. Wait or stop it first.",
        )

    def assert_idle(self) -> None:
        """Reject manual hardware or calibration work while a job owns the scanner."""
        with self.job_lock:
            active_job = self.active_job
        if active_job is not None:
            raise self._busy_error(active_job)

    def start_background_job(
        self, name: str, target_fn: Any, setup: Optional[Callable[[], None]] = None
    ) -> None:
        with self.job_lock:
            if self.active_job is not None:
                raise self._busy_error(self.active_job)
            self.active_job = name
            if setup is not None:
                try:
                    setup()
                except Exception:
                    self.active_job = None
                    raise

        def runner() -> None:
            emitter = self.make_emitter()
            try:
                target_fn(emitter)
            except Exception as exc:
                emitter.error(str(exc), fix="Check logs and hardware/network status.")
            finally:
                with self.job_lock:
                    self.active_job = None
                    self.scan_control = None

        threading.Thread(target=runner, daemon=True).start()


# =============================================================================
# Demo mode simulator
# =============================================================================
def _run_demo_scan_and_process(
    hub: ScannerHub,
    scan_name: str,
    quick: bool,
    control: ScanControl,
    emitter: EventEmitter,
) -> None:
    cfg = hub.cfg
    sample_path = _ensure_demo_sample_ply(resolve_project_path(cfg["paths"]["sample_ply"]))
    pts, cols = load_ply_points(sample_path)
    if cols is None:
        cols = np.tile([0.4, 0.75, 1.0], (pts.shape[0], 1))
    cols_255 = np.clip(cols * 255.0, 0, 255).astype(int)

    # Sort points by azimuth around Z so they appear progressively as the laser sweeps 0..360 deg
    az = (np.rad2deg(np.arctan2(pts[:, 1], pts[:, 0])) + 360.0) % 360.0
    order = np.argsort(az)
    pts = pts[order]
    cols_255 = cols_255[order]
    az = az[order]

    step_deg = float(cfg["scan"]["quick_step_deg"] if quick else cfg["scan"]["full_step_deg"])
    photo_deg = float(cfg["scan"]["photo_step_deg"])
    laser_steps = max(1, int(round(360.0 / step_deg)))
    photo_steps = max(1, int(round(360.0 / photo_deg)))
    total_units = laser_steps + photo_steps
    delay_s = float(cfg["server"].get("demo_step_delay_s", 0.05))

    hub.emit("state", {
        "mode": "scanning",
        "demo_mode": True,
        "current_scan": scan_name,
        "status_text": "Measuring with lasers… 0%",
        "progress": 0.0,
    })
    emitter.emit("lights", on=False)
    emitter.log(f"[DEMO MODE] Starting simulated scan '{scan_name}' ({laser_steps} laser steps)...")

    angle_deg = 0.0
    stopped = False

    def wait_demo_door() -> bool:
        while hub.state.get("demo_door_open"):
            if not control.pause_event.is_set():
                control.pause("door")
                hub.emit("state", {"door_open": True, "paused_reason": "door"})
                emitter.emit("door", open=True)
                emitter.log(
                    "Door open. Scan paused. Close the door, check nobody moved the plate, then press Resume."
                )
            if not control.wait_if_paused(emitter):
                return False
        return True

    i = 0
    while i < laser_steps:
        if not wait_demo_door():
            stopped = True
            break

        next_angle = (i + 1) * step_deg
        for cid in (1, 2, 3):
            emitter.emit("laser", active_laser=cid)
            emitter.emit("capture", round="laser", kind="laser", cam_id=cid, angle_deg=angle_deg)
            time.sleep(delay_s * 0.2)
        emitter.emit("laser", active_laser=0)

        # Emit points falling in this angular slice
        in_slice = (az >= angle_deg) & (az < next_angle)
        if np.any(in_slice):
            emitter.emit(
                "points",
                points=np.round(pts[in_slice], 2).tolist(),
                colors=cols_255[in_slice].tolist(),
            )

        pct = (i + 1) / total_units * 100.0
        eta_s = (total_units - (i + 1)) * delay_s
        emitter.emit(
            "progress",
            round="laser",
            percent=round(pct, 1),
            eta_s=round(eta_s, 1),
            message=f"Measuring with lasers… {int(round((i + 1) / laser_steps * 100))}%",
        )
        if hub.state.get("demo_door_open"):
            continue
        angle_deg = next_angle
        i += 1
        emitter.emit("angle", angle_deg=angle_deg)
        time.sleep(delay_s * 0.5)

    if not stopped:
        emitter.emit("lights", on=True)
        emitter.log("[DEMO MODE] Starting simulated lit photo round (LED lamp ON)...")
        for j in range(photo_steps):
            if not wait_demo_door():
                stopped = True
                break
            for cid in (1, 2, 3):
                emitter.emit("capture", round="photo", kind="photo", cam_id=cid, angle_deg=angle_deg)
            done = laser_steps + j + 1
            pct = done / total_units * 100.0
            emitter.emit(
                "progress",
                round="photo",
                percent=round(pct, 1),
                eta_s=round((total_units - done) * delay_s, 1),
                message=f"Taking photos for the AI… {int(round((j + 1) / photo_steps * 100))}%",
            )
            if hub.state.get("demo_door_open"):
                continue
            angle_deg += photo_deg
            emitter.emit("angle", angle_deg=angle_deg)
            time.sleep(delay_s)
        emitter.emit("lights", on=False)

    if stopped:
        hub.emit("state", {"mode": "idle", "status_text": "Scan stopped"})
        emitter.log("[DEMO MODE] Scan stopped.")
        return

    hub.emit("state", {"mode": "processing", "status_text": "AI is building the shape…"})
    emitter.log("[DEMO MODE] Running simulated alignment & scaling onto 50 mm laser cube...")
    time.sleep(1.2)
    demo_name, summary = _ensure_demo_scan_outputs(cfg, sample_path)
    hub.emit("state", {
        "mode": "result",
        "current_scan": demo_name,
        "active_result": summary,
        "progress": 100.0,
        "status_text": "Done!",
    })
    emitter.emit("result_ready", result=summary)
    emitter.log("[DEMO MODE] Done! Result shown on Visitor screen.")


def _parse_hspr(value: Any) -> Optional[float]:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0.0 else None


def migrate_turntable_hspr(cfg: Dict[str, Any]) -> List[int]:
    """Mark turntable calibrations captured with a different (or unknown) hspr as stale."""
    current = float(cfg["hardware"]["halfsteps_per_plate_rev"])
    stale: List[int] = []
    for cam in cfg["hardware"]["cameras"]:
        cid = int(cam["id"])
        data = load_calib(cfg, cid)
        if not data or "R_table" not in data:
            continue
        captured = _parse_hspr(data.get("hspr_at_capture"))
        if captured is not None and abs(captured - current) <= max(1e-6, abs(current) * 1e-6):
            continue
        stale.append(cid)
        if not data.get("turntable_stale"):
            data["turntable_stale"] = True
            data["turntable_check"] = None
            save_calib(cfg, cid, data)
    return stale


def _normalize_client_ip(host: str) -> str:
    h = (host or "").strip()
    if h.startswith("::ffff:"):
        h = h[7:]
    if h in ("::1", "localhost"):
        return "127.0.0.1"
    return h


def _safe_all_off(cfg: Dict[str, Any], hub: Optional[ScannerHub] = None) -> Dict[str, Any]:
    """Stop the active job and reach real hardware even while Demo mode is on."""
    if hub is not None and hub.scan_control is not None:
        try:
            hub.scan_control.stop()
        except Exception:
            pass
    configured = has_hardware_secrets(cfg)
    if configured:
        HardwareClient(cfg).all_off(confirm=True)
    if hub is not None:
        hub.emit("laser", {"active_laser": 0})
        hub.emit("lights", {"on": False})
    return {"configured": configured, "confirmed": configured}


# =============================================================================
# FastAPI app factory
# =============================================================================
_PUBLIC_HARDWARE_FIELDS = (
    "wifi_ssid",
    "controller_ip",
    "controller_port",
    "laptop_scanner_ip",
    "http_timeout_s",
    "step_timeout_s",
    "capture_retries",
    "retry_delay_s",
    "settle_ms",
    "halfsteps_per_plate_rev",
    "lights_active_high",
    "cameras",
    "hspr_measured",
)
_PUBLIC_SERVER_FIELDS = (
    "host",
    "port",
    "demo_step_delay_s",
    "internet_check_host",
    "internet_check_port",
    "internet_check_timeout_s",
)
_PUBLIC_QUIZ_FIELDS = ("draw_mode", "claim_window_minutes", "public_url")
_PUBLIC_KIOSK_FIELDS = (
    "high_priority",
    "quiz_win_score",
    "quiz_question_count",
    "quiz_seconds_per_question",
    "demo_mode_default",
)


def public_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Return only non-secret display/runtime settings for browsers."""
    hardware = cfg.get("hardware") or {}
    server = cfg.get("server") or {}
    quiz = cfg.get("quiz") or {}
    kiosk = cfg.get("kiosk") or {}
    return {
        "project_name": cfg.get("project_name"),
        "hardware": {
            key: copy.deepcopy(hardware[key])
            for key in _PUBLIC_HARDWARE_FIELDS
            if key in hardware
        },
        "scan": copy.deepcopy(cfg.get("scan") or {}),
        "calibration": copy.deepcopy(cfg.get("calibration") or {}),
        "processing": copy.deepcopy(cfg.get("processing") or {}),
        "paths": copy.deepcopy(cfg.get("paths") or {}),
        "server": {
            key: copy.deepcopy(server[key])
            for key in _PUBLIC_SERVER_FIELDS
            if key in server
        },
        "quiz": {
            key: copy.deepcopy(quiz[key])
            for key in _PUBLIC_QUIZ_FIELDS
            if key in quiz
        },
        "kiosk": {
            key: copy.deepcopy(kiosk[key])
            for key in _PUBLIC_KIOSK_FIELDS
            if key in kiosk
        },
    }


_HOUR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9:_-]{8,128}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _require_closed_hour(hour: str) -> None:
    if not _HOUR_RE.fullmatch(hour or ""):
        raise HTTPException(status_code=400, detail="A valid Colombo hour is required.")
    try:
        start = datetime.strptime(hour, "%Y-%m-%dT%H").replace(tzinfo=COLOMBO)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="A valid Colombo hour is required.") from exc
    if datetime.now(timezone.utc) < start + timedelta(hours=1):
        raise HTTPException(status_code=400, detail="That hour is still open. Draw it after it closes.")


def _cloud_error_response(exc: QuizCloudError) -> JSONResponse:
    status = exc.status if 400 <= exc.status <= 599 else 502
    body: Dict[str, Any] = {"detail": exc.message, "cloud_status": exc.status}
    draw = public_draw((exc.body or {}).get("draw"))
    if draw:
        body["draw"] = draw
    return JSONResponse(status_code=status, content=body)


def _cache_existing_draw(hub: "ScannerHub", exc: QuizCloudError) -> None:
    draw = public_draw((exc.body or {}).get("draw"))
    if draw:
        hub.emit("quiz_draw", {"draw": draw, "server_time": _now_iso()})


def create_app(cfg: Dict[str, Any]) -> FastAPI:
    hub = ScannerHub(cfg)
    quiz_sync_cache = QuizSyncCache(
        data_file_path(cfg, "quiz_sync_cache.json"),
        cloud_settings(cfg)["sync_token"],
    )
    redeem_queue = RedeemQueue(
        data_file_path(cfg, "quiz_redeem_queue.json"),
        cloud_settings(cfg)["sync_token"],
    )
    quiz_sync = QuizSyncService(cfg, quiz_sync_cache, queue=redeem_queue, client_factory=client_from_config)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        hub.loop = asyncio.get_running_loop()
        quiz_sync.start()

        migrated = migrate_turntable_hspr(cfg)
        if migrated:
            hub.make_emitter().log(
                "Turntable calibration is stale for camera(s) "
                f"{', '.join(str(cid) for cid in migrated)}: captured with a different "
                "turntable scale. Redo the turntable step."
            )

        def sync_turntable_scale() -> None:
            if hub.state.get("demo_mode"):
                return
            try:
                HardwareClient(cfg).configure_turntable(
                    float(cfg["hardware"]["halfsteps_per_plate_rev"])
                )
            except Exception as exc:
                hub.make_emitter().log(
                    f"Turntable scale not sent to the controller at start-up: {exc}",
                    level="warn",
                )

        threading.Thread(target=sync_turntable_scale, daemon=True).start()
        try:
            yield
        finally:
            quiz_sync.stop()
            try:
                _safe_all_off(cfg, hub)
            except Exception as exc:
                hub.make_emitter().log(f"All-off failed during shutdown: {exc}", level="warn")

    app = FastAPI(title="3D Scanner API", lifespan=lifespan)
    app.state.hub = hub
    _, scans_dir = ensure_runtime_dirs(cfg)
    _ensure_demo_sample_ply(resolve_project_path(cfg["paths"]["sample_ply"]))

    def turntable_stale_cameras() -> List[int]:
        stale: List[int] = []
        for cam in cfg["hardware"]["cameras"]:
            cid = int(cam["id"])
            data = load_calib(cfg, cid)
            if data and data.get("turntable_stale"):
                stale.append(cid)
        return stale

    def mark_turntable_stale() -> List[int]:
        stale: List[int] = []
        for cam in cfg["hardware"]["cameras"]:
            cid = int(cam["id"])
            data = load_calib(cfg, cid)
            if data and "R_table" in data:
                data["turntable_stale"] = True
                data["turntable_check"] = None
                save_calib(cfg, cid, data)
                stale.append(cid)
        return stale

    def apply_turntable_hspr(new_hspr: float, measured: bool = True) -> Dict[str, Any]:
        hub.assert_idle()
        value = float(new_hspr)
        if not 1000.0 <= value <= 200000.0:
            raise HTTPException(status_code=400, detail="hspr must be between 1000 and 200000.")
        old = float(cfg["hardware"]["halfsteps_per_plate_rev"])
        changed = abs(value - old) > max(1e-9, old * 1e-6)

        cfg["hardware"]["halfsteps_per_plate_rev"] = value
        cfg["hardware"]["hspr_measured"] = bool(measured)
        save_config(cfg)
        stale = mark_turntable_stale() if changed else []

        pushed = False
        warning = ""
        if not hub.state.get("demo_mode", False):
            try:
                HardwareClient(cfg).configure_turntable(value)
                pushed = True
            except Exception as exc:
                warning = str(exc)
                hub.make_emitter().log(
                    f"Turntable scale saved, but the controller did not accept it: {exc}",
                    level="warn",
                )

        return {
            "saved": True,
            "halfsteps_per_plate_rev": value,
            "hspr_measured": bool(measured),
            "pushed": pushed,
            "warning": warning,
            "stale_cameras": stale,
        }

    trusted_ips = {"127.0.0.1"} | {
        _normalize_client_ip(str(ip))
        for ip in cfg.get("server", {}).get("trusted_ips", ["127.0.0.1", "10.0.0.2"])
    }
    protected_prefixes = (
        "/api/hardware/",
        "/api/scan/",
        "/api/calibration/",
        "/api/process/",
        "/api/visitor/",
        "/api/turntable",
        "/api/demo",
    )

    @app.middleware("http")
    async def restrict_control_routes(request: Any, call_next: Any) -> Any:
        path = request.url.path
        is_protected = path == "/api/demo" or path.startswith(protected_prefixes)
        if is_protected:
            client_host = _normalize_client_ip(request.client.host if request.client else "")
            if client_host not in trusted_ips:
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": f"Forbidden: {client_host or 'unknown'} is not in server.trusted_ips"
                    },
                )
        return await call_next(request)

    # -------------------------------------------------------------------------
    # WebSocket live event stream
    # -------------------------------------------------------------------------
    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        hub.clients.add(websocket)
        try:
            await websocket.send_text(
                json.dumps(
                    {
                        "type": "state_snapshot",
                        "state": hub.state,
                        "leaderboard": hub.quiz.get_leaderboard(),
                        "quiz_draw": hub.quiz_draw,
                        "server_time": _now_iso(),
                    }
                )
            )
            while True:
                # Keep socket open; clients can send lightweight pings
                await websocket.receive_text()
        except WebSocketDisconnect:
            hub.clients.discard(websocket)
        except Exception:
            hub.clients.discard(websocket)

    # -------------------------------------------------------------------------
    # Status, health, network & hardware test endpoints
    # -------------------------------------------------------------------------
    @app.get("/api/config")
    def get_config() -> Dict[str, Any]:
        return public_config(cfg)

    @app.get("/api/health")
    def get_health() -> Dict[str, Any]:
        if hub.state["demo_mode"]:
            health = {"controller": True, "cameras": {"1": True, "2": True, "3": True}, "demo": True}
            door_open = bool(hub.state.get("demo_door_open", False))
            coils_energized = not bool(hub.state.get("demo_motor_released", False))
        else:
            client = HardwareClient(cfg)
            health = client.check_health()
            health["demo"] = False
            door_open = None
            coils_energized = None
            if health["controller"]:
                try:
                    status = client.get_status(timeout_s=1.5)
                    door_open = bool(status.door_open)
                    coils_energized = status.coils_energized
                except Exception:
                    pass

        bat = psutil.sensors_battery()
        return {
            **health,
            "door_open": door_open,
            "coils_energized": coils_energized,
            "cpu_percent": psutil.cpu_percent(interval=None),
            "ram_percent": psutil.virtual_memory().percent,
            "charger_plugged": bool(bat.power_plugged) if bat is not None else None,
            "active_job": hub.active_job,
            "state": hub.state,
        }

    @app.get("/api/network")
    def get_network() -> Dict[str, Any]:
        hw = HardwareClient(cfg).check_health() if not hub.state["demo_mode"] else {
            "controller": True,
            "cameras": {"1": True, "2": True, "3": True},
        }
        inet = check_internet_reachable(cfg)
        adapters = get_local_ipv4_addresses()
        port = int(cfg["server"]["port"])

        # Pick best IP for QR code (prefer Scanner3D 192.168.4.2 for phones on Scanner3D AP)
        scanner_ip = str(cfg["hardware"].get("laptop_scanner_ip", "192.168.4.2"))
        has_scanner_ip = any(a["ip"] == scanner_ip for a in adapters)
        qr_ip = scanner_ip if has_scanner_ip else (adapters[0]["ip"] if adapters else "127.0.0.1")

        local_quiz_url = f"http://{qr_ip}:{port}/quiz"
        cloud_quiz_url = str(cfg.get("quiz", {}).get("public_url") or "").strip()
        return {
            "hardware_reachable": hw["controller"] and any(hw["cameras"].values()),
            "hardware_detail": hw,
            "internet": inet,
            "adapters": adapters,
            "quiz_url": cloud_quiz_url or local_quiz_url,
            "quiz_local_url": local_quiz_url,
            "quiz_cloud_url": cloud_quiz_url,
            "visitor_urls": [f"http://{a['ip']}:{port}/visitor" for a in adapters],
        }

    @app.post("/api/demo")
    def set_demo_mode(enabled: Optional[bool] = None, door_open: Optional[bool] = None) -> Dict[str, Any]:
        if enabled is None and door_open is None:
            enabled = True
        if enabled is not None:
            if bool(enabled) != bool(hub.state["demo_mode"]) and hub.active_job is not None:
                raise HTTPException(status_code=409, detail="Cannot change demo mode while a job is running.")
            hub.state["demo_mode"] = bool(enabled)
        if door_open is not None:
            hub.state["demo_door_open"] = bool(door_open)
        hub.emit("state", {
            "demo_mode": bool(hub.state["demo_mode"]),
            "door_open": bool(hub.state.get("demo_door_open", False)),
        })
        if enabled is not None:
            hub.make_emitter().log(f"Demo mode {'ENABLED' if enabled else 'DISABLED'}.")
        return {
            "demo_mode": hub.state["demo_mode"],
            "door_open": bool(hub.state.get("demo_door_open", False)),
        }

    @app.get("/api/camera/{cam_id}/snapshot")
    def camera_snapshot(cam_id: int) -> Response:
        if hub.state["demo_mode"]:
            img = np.zeros((240, 320, 3), dtype=np.uint8)
            img[:] = (22, 28, 36)
            cv2.putText(img, f"DEMO CAM {cam_id}", (55, 125), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (90, 210, 160), 2)
            ok, buf = cv2.imencode(".jpg", img)
            return Response(content=buf.tobytes(), media_type="image/jpeg")

        try:
            jpg = HardwareClient(cfg).capture_jpeg(cam_id)
            return Response(content=jpg, media_type="image/jpeg")
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/hardware/lights")
    def test_lights(req: HardwareToggleRequest) -> Dict[str, Any]:
        hub.assert_idle()
        if not hub.state["demo_mode"]:
            HardwareClient(cfg).set_lights(req.on)
        hub.emit("lights", {"on": req.on})
        return {"lights_on": req.on}

    @app.post("/api/hardware/laser")
    def test_laser(req: HardwareToggleRequest) -> Dict[str, Any]:
        hub.assert_idle()
        if req.id == 0 and req.on:
            raise HTTPException(status_code=400, detail="Laser id 0 is all-off only.")
        if req.id < 0 or req.id > 3:
            raise HTTPException(status_code=400, detail="Laser id must be 0..3.")
        if not hub.state["demo_mode"]:
            HardwareClient(cfg).set_laser(req.id, req.on)
        hub.emit("laser", {"active_laser": req.id if req.on else 0})
        return {"id": req.id, "on": req.on}

    @app.post("/api/hardware/step")
    def test_step(req: StepRequest) -> Dict[str, Any]:
        hub.assert_idle()
        if hub.state["demo_mode"]:
            new_ang = hub.state["angle_deg"] + req.deg
        else:
            new_ang = HardwareClient(cfg).step_deg(req.deg)
        hub.emit("laser", {"active_laser": 0})
        hub.emit("angle", {"angle_deg": new_ang})
        return {"angle_deg": new_ang}

    @app.post("/api/hardware/zero")
    def zero_plate() -> Dict[str, Any]:
        hub.assert_idle()
        if not hub.state["demo_mode"]:
            HardwareClient(cfg).zero_plate()
        hub.emit("laser", {"active_laser": 0})
        hub.emit("angle", {"angle_deg": 0.0})
        return {"angle_deg": 0.0}

    @app.post("/api/hardware/release")
    def release_motor() -> Dict[str, Any]:
        hub.assert_idle()
        if hub.state["demo_mode"]:
            hub.state["demo_motor_released"] = True
        else:
            HardwareClient(cfg).release_motor()
        hub.emit("laser", {"active_laser": 0})
        return {"released": True}

    @app.post("/api/hardware/all-off")
    def hardware_all_off() -> Dict[str, Any]:
        try:
            result = _safe_all_off(cfg, hub)
        except HardwareAllOffError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"ok": True, **result}

    # -------------------------------------------------------------------------
    # Turntable scale
    # -------------------------------------------------------------------------
    @app.get("/api/turntable")
    def get_turntable() -> Dict[str, Any]:
        hspr = float(cfg["hardware"]["halfsteps_per_plate_rev"])
        active: Optional[float] = None
        if not hub.state["demo_mode"]:
            client = HardwareClient(cfg)
            # One short ping first: /status retries three times and would stall the poll.
            if client.ping_controller():
                try:
                    active = client.get_status(timeout_s=1.0).hspr
                except Exception:
                    active = None
        return {
            "halfsteps_per_plate_rev": hspr,
            "hspr_measured": bool(cfg["hardware"].get("hspr_measured", False)),
            "active_hspr": active,
            "stale_cameras": turntable_stale_cameras(),
            "last_turn": hub.last_turn,
        }

    @app.post("/api/turntable/apply")
    def apply_turntable(req: TurntableApplyRequest) -> Dict[str, Any]:
        return apply_turntable_hspr(req.hspr, measured=req.measured)

    @app.post("/api/turntable/confirm")
    def confirm_turntable() -> Dict[str, Any]:
        hub.assert_idle()
        if not cfg["hardware"].get("hspr_measured", False):
            cfg["hardware"]["hspr_measured"] = True
            save_config(cfg)
        return {"hspr_measured": True}

    @app.post("/api/turntable/manual")
    def apply_turntable_manual(req: TurntableManualRequest) -> Dict[str, Any]:
        try:
            new = manual_hspr_correction(
                float(cfg["hardware"]["halfsteps_per_plate_rev"]), req.degrees_short
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return apply_turntable_hspr(new, measured=True)

    @app.post("/api/turntable/turn-revolution")
    def turn_revolution() -> Dict[str, Any]:
        def job(emitter: EventEmitter) -> None:
            hub.last_turn = None
            client = HardwareClient(cfg)
            try:
                client.configure_turntable(float(cfg["hardware"]["halfsteps_per_plate_rev"]))
                for target in (90.0, 180.0, 270.0, 360.0):
                    client.goto_deg(target)
                    emitter.emit(
                        "progress",
                        {"percent": target / 3.6, "message": f"Turned {target:.0f}° of 360°"},
                    )
                hub.last_turn = {
                    "done": True,
                    "commanded_deg": 360.0,
                    "at": datetime.now().isoformat(timespec="seconds"),
                }
                emitter.log(
                    "One full revolution finished. Enter how many degrees it stopped short or over."
                )
            finally:
                try:
                    client.all_off()
                except Exception:
                    pass

        hub.start_background_job("turntable_rev", job)
        return {"started": True}

    # -------------------------------------------------------------------------
    # Scan control
    # -------------------------------------------------------------------------
    @app.post("/api/scan/start")
    def start_scan(req: ScanStartRequest) -> Dict[str, Any]:
        hub.assert_idle()
        scan_name = (req.name or "").strip() or datetime.now().strftime("scan_%Y%m%d_%H%M%S")
        clean_name = "".join(ch for ch in scan_name if ch.isalnum() or ch in "_-")
        if not clean_name:
            raise HTTPException(status_code=400, detail="Invalid scan name.")

        use_demo = bool(req.demo or hub.state["demo_mode"])
        if not use_demo and turntable_stale_cameras():
            raise HTTPException(
                status_code=409,
                detail="Turntable scale changed. Redo the turntable step for all 3 cameras.",
            )
        if not use_demo:
            try:
                status = HardwareClient(cfg).get_status(timeout_s=1.5)
            except DoorOpenError as exc:
                raise HTTPException(status_code=409, detail="error 409 door open") from exc
            except Exception as exc:
                raise HTTPException(
                    status_code=503,
                    detail="Cannot read the door sensor. Check the controller and try again.",
                ) from exc
            if status.door_open is None:
                raise HTTPException(
                    status_code=409,
                    detail="Door state unknown. Check the door sensor and controller, then try again.",
                )
            if status.door_open:
                raise HTTPException(status_code=409, detail="error 409 door open")
        control = ScanControl()

        def prepare_scan() -> None:
            hub.state["demo_mode"] = use_demo
            hub.state["paused_reason"] = None
            hub.state["demo_motor_released"] = False
            hub.scan_control = control

        def job(emitter: EventEmitter) -> None:
            if use_demo:
                _run_demo_scan_and_process(hub, clean_name, req.quick, control, emitter)
                return
            hub.emit("state", {
                "mode": "scanning",
                "current_scan": clean_name,
                "progress": 0.0,
                "status_text": "Starting scan…",
            })
            try:
                run_capture(
                    cfg=cfg,
                    scan_name=clean_name,
                    quick=req.quick,
                    capture_dark=req.capture_dark,
                    emitter=emitter,
                    control=control,
                )
            except Exception:
                # Never leave the Operator screen stuck on "scanning" after an abort.
                hub.emit("state", {"mode": "idle", "status_text": "Scan stopped"})
                raise
            hub.emit("state", {"mode": "idle", "status_text": f"Captured {clean_name}"})

        hub.start_background_job(f"scan:{clean_name}", job, setup=prepare_scan)
        return {"started": True, "scan_name": clean_name, "demo": use_demo}

    @app.post("/api/scan/pause")
    def pause_scan() -> Dict[str, Any]:
        if hub.scan_control is None:
            return {"paused": False}
        control = hub.scan_control
        if control.pause_event.is_set():
            if control.pause_reason == "door":
                if hub.state.get("demo_mode"):
                    door_open = bool(hub.state.get("demo_door_open", False))
                    coils_energized = not bool(hub.state.get("demo_motor_released", False))
                else:
                    try:
                        status = HardwareClient(cfg).get_status(timeout_s=1.5)
                    except Exception as exc:
                        raise HTTPException(
                            status_code=503,
                            detail="Cannot read door and motor state. Check the controller and try again.",
                        ) from exc
                    door_open = status.door_open
                    coils_energized = status.coils_energized
                if door_open is None:
                    raise HTTPException(
                        status_code=409,
                        detail="Door state unknown. Check the door sensor and controller, then try again.",
                    )
                if door_open:
                    raise HTTPException(status_code=409, detail="Door open")
                if coils_energized is None:
                    raise HTTPException(
                        status_code=409,
                        detail="Motor state unknown. Stop and start a new scan.",
                    )
                if coils_energized is False:
                    raise HTTPException(
                        status_code=409,
                        detail="Plate position lost. Stop and start a new scan.",
                    )
            control.resume()
            hub.emit("state", {"paused_reason": None})
            return {"paused": False}
        control.pause("operator")
        hub.emit("state", {"paused_reason": "operator"})
        return {"paused": True}

    @app.post("/api/scan/stop")
    def stop_scan() -> Dict[str, Any]:
        if hub.scan_control is not None:
            hub.scan_control.stop()
        all_off_error: Optional[HardwareAllOffError] = None
        result: Dict[str, Any] = {"configured": False, "confirmed": False}
        try:
            result = _safe_all_off(cfg, hub)
        except HardwareAllOffError as exc:
            all_off_error = exc
        hub.emit("state", {"paused_reason": None})
        if all_off_error is not None:
            raise HTTPException(status_code=503, detail=str(all_off_error)) from all_off_error
        return {"stopping": True, "all_off_confirmed": bool(result.get("confirmed"))}

    # -------------------------------------------------------------------------
    # Calibration Wizard API
    # -------------------------------------------------------------------------
    @app.get("/api/calibration/status")
    def calib_status() -> Dict[str, Any]:
        cams: Dict[str, Any] = {}
        for cam in cfg["hardware"]["cameras"]:
            cid = int(cam["id"])
            data = load_calib(cfg, cid)
            cams[str(cid)] = {
                "name": cam["name"],
                "board_face": cam.get("board_face", "up"),
                "has_intrinsics": bool(data and "K" in data),
                "has_turntable": bool(data and "R_table" in data),
                "has_laser": bool(data and "laser_plane" in data),
                "errors": data.get("errors", {}) if data else {},
                "turntable_check": data.get("turntable_check") if data else None,
                "turntable_stale": bool(data.get("turntable_stale", False)) if data else False,
                "staged_intrinsics": len(hub.calib_intrinsics_files[cid]),
                "staged_laser_poses": len(hub.calib_laser_pairs[cid]),
            }
        return {
            "cameras": cams,
            "hspr_current": float(cfg["hardware"]["halfsteps_per_plate_rev"]),
            "hspr_measured": bool(cfg["hardware"].get("hspr_measured", False)),
        }

    @app.post("/api/calibration/{cam_id}/intrinsics/capture")
    def calib_capture_intrinsic(cam_id: int) -> Dict[str, Any]:
        hub.assert_idle()
        calib_dir, _ = ensure_runtime_dirs(cfg)
        out_dir = calib_dir / "raw" / "intrinsics" / f"cam{cam_id}"
        out_dir.mkdir(parents=True, exist_ok=True)
        client = HardwareClient(cfg)
        # Lights on so the board is visible inside the dark enclosure; always switched back off.
        try:
            client.set_lights(True)
            time.sleep(0.6)
            jpg = client.capture_jpeg(cam_id)
        finally:
            try:
                client.set_lights(False)
            except Exception:
                pass
        arr = np.frombuffer(jpg, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        cols, rows, _, _ = board_params(cfg, cam_id)
        corners = find_checkerboard_corners(img, cols, rows) if img is not None else None
        if corners is None:
            return {"detected": False, "count": len(hub.calib_intrinsics_files[cam_id])}
        idx = len(hub.calib_intrinsics_files[cam_id])
        p = out_dir / f"wiz_{idx:02d}.jpg"
        p.write_bytes(jpg)
        hub.calib_intrinsics_files[cam_id].append(p)
        return {"detected": True, "count": len(hub.calib_intrinsics_files[cam_id])}

    @app.post("/api/calibration/{cam_id}/intrinsics/solve")
    def calib_solve_intrinsics(cam_id: int) -> Dict[str, Any]:
        hub.assert_idle()
        files = list(hub.calib_intrinsics_files[cam_id])
        if not files:
            calib_dir, _ = ensure_runtime_dirs(cfg)
            raw_dir = calib_dir / "raw" / "intrinsics" / f"cam{cam_id}"
            files = sorted(raw_dir.glob("*.jpg")) if raw_dir.exists() else []
        res = calibrate_intrinsics(cfg, cam_id, files, emitter=hub.make_emitter())
        return {"ok": True, "errors": res.get("errors", {})}

    @app.post("/api/calibration/{cam_id}/turntable")
    def calib_run_turntable(cam_id: int) -> Dict[str, Any]:
        def job(emitter: EventEmitter) -> None:
            pairs = capture_turntable_sweep(cfg, cam_id, emitter=emitter)
            calibrate_turntable(cfg, cam_id, pairs, emitter=emitter)

        hub.start_background_job(f"calib_turntable:{cam_id}", job)
        return {"started": True}

    @app.post("/api/calibration/{cam_id}/laser/capture_pose")
    def calib_capture_laser_pose(cam_id: int) -> Dict[str, Any]:
        hub.assert_idle()
        calib_dir, _ = ensure_runtime_dirs(cfg)
        out_dir = calib_dir / "raw" / "laser" / f"cam{cam_id}"
        out_dir.mkdir(parents=True, exist_ok=True)
        client = HardwareClient(cfg)
        idx = len(hub.calib_laser_pairs[cam_id])
        try:
            client.set_laser(0, False)
            client.set_lights(True)
            time.sleep(0.6)
            board_jpg = client.capture_jpeg(cam_id)
            board_path = out_dir / f"wiz_pose_{idx:02d}_board.jpg"
            board_path.write_bytes(board_jpg)

            client.set_lights(False)
            client.set_laser(cam_id, True)
            time.sleep(0.3)
            laser_jpg = client.capture_jpeg(cam_id)
            client.set_laser(cam_id, False)
            laser_path = out_dir / f"wiz_pose_{idx:02d}_laser.jpg"
            laser_path.write_bytes(laser_jpg)
        finally:
            try:
                client.set_laser(0, False)
                client.set_lights(False)
            except Exception:
                pass

        hub.calib_laser_pairs[cam_id].append((laser_path, board_path))
        return {"poses": len(hub.calib_laser_pairs[cam_id])}

    @app.post("/api/calibration/{cam_id}/laser/solve")
    def calib_solve_laser(cam_id: int) -> Dict[str, Any]:
        hub.assert_idle()
        pairs = list(hub.calib_laser_pairs[cam_id])
        if not pairs:
            calib_dir, _ = ensure_runtime_dirs(cfg)
            raw_dir = calib_dir / "raw" / "laser" / f"cam{cam_id}"
            lasers = sorted(raw_dir.glob("*_laser.*")) if raw_dir.exists() else []
            for lp in lasers:
                bp = lp.with_name(lp.name.replace("_laser", "_board"))
                pairs.append((lp, bp if bp.exists() else None))
        res = calibrate_laser(cfg, cam_id, pairs, emitter=hub.make_emitter())
        return {"ok": True, "errors": res.get("errors", {})}

    # -------------------------------------------------------------------------
    # Processing pipeline & automatic AI (with offline laser-only fallback)
    # -------------------------------------------------------------------------
    @app.post("/api/process/{scan_name}/mask")
    def proc_mask(scan_name: str) -> Dict[str, Any]:
        def job(emitter: EventEmitter) -> None:
            hub.emit("state", {"mode": "processing", "current_scan": scan_name, "status_text": "Cutting out object (SAM 2)…"})
            generate_masks(cfg, scan_name, emitter=emitter)
            hub.emit("state", {"mode": "idle", "status_text": "Masks complete"})

        hub.start_background_job(f"mask:{scan_name}", job)
        return {"started": True}

    @app.post("/api/process/{scan_name}/laser")
    def proc_laser(scan_name: str) -> Dict[str, Any]:
        def job(emitter: EventEmitter) -> None:
            hub.emit("state", {"mode": "processing", "current_scan": scan_name, "status_text": "Building laser 3D points…"})
            run_laser_scan(cfg, scan_name, emitter=emitter)
            hub.emit("state", {"mode": "idle", "status_text": "Laser cloud complete"})

        hub.start_background_job(f"laser:{scan_name}", job)
        return {"started": True}

    @app.post("/api/process/{scan_name}/keyframes")
    def proc_keyframes(scan_name: str) -> Dict[str, Any]:
        def job(emitter: EventEmitter) -> None:
            hub.emit("state", {"mode": "processing", "current_scan": scan_name, "status_text": "Packaging keyframes…"})
            pick_keyframes(cfg, scan_name, emitter=emitter)
            hub.emit("state", {"mode": "idle", "status_text": "keyframes.zip ready"})

        hub.start_background_job(f"keyframes:{scan_name}", job)
        return {"started": True}

    @app.post("/api/process/{scan_name}/ai")
    def proc_ai_and_merge(scan_name: str) -> Dict[str, Any]:
        def job(emitter: EventEmitter) -> None:
            hub.emit("state", {"mode": "processing", "current_scan": scan_name, "status_text": "AI is building the shape…"})
            try:
                ai_mesh = run_huggingface_ai(cfg, scan_name, emitter=emitter)
                summary = merge_ai_with_laser(cfg, scan_name, ai_mesh, emitter=emitter)
                status_msg = (
                    "Showing laser scan (AI fit not good enough)"
                    if summary.get("low_confidence")
                    else "Done!"
                )
                hub.emit("state", {
                    "mode": "result",
                    "current_scan": scan_name,
                    "active_result": summary,
                    "progress": 100.0,
                    "status_text": status_msg,
                })
                emitter.emit("result_ready", result=summary)
            except Exception as exc:
                emitter.log(
                    f"AI step skipped ({exc}). Finishing with laser-only model—connect internet and click 'Retry AI' anytime.",
                    level="warn",
                )
                summary = build_laser_only_result(cfg, scan_name, emitter=emitter)
                hub.emit("state", {
                    "mode": "result",
                    "current_scan": scan_name,
                    "active_result": summary,
                    "progress": 100.0,
                    "status_text": "Done (laser-only fallback)",
                })
                emitter.emit("result_ready", result=summary)

        hub.start_background_job(f"ai:{scan_name}", job)
        return {"started": True}

    @app.post("/api/process/{scan_name}/import-ai")
    async def proc_import_ai(scan_name: str, file: UploadFile = File(...)) -> Dict[str, Any]:
        scan_dir = scans_dir / scan_name
        if not scan_dir.exists():
            raise HTTPException(status_code=404, detail=f"Scan '{scan_name}' not found.")
        suffix = Path(file.filename or "mesh.obj").suffix.lower() or ".obj"
        dst = scan_dir / f"ai_mesh{suffix}"
        content = await file.read()
        dst.write_bytes(content)

        def job(emitter: EventEmitter) -> None:
            hub.emit("state", {"mode": "processing", "current_scan": scan_name, "status_text": "Scaling AI mesh to laser points…"})
            summary = merge_ai_with_laser(cfg, scan_name, dst, emitter=emitter)
            hub.emit("state", {
                "mode": "result",
                "current_scan": scan_name,
                "active_result": summary,
                "progress": 100.0,
                "status_text": "Done!",
            })
            emitter.emit("result_ready", result=summary)

        hub.start_background_job(f"merge:{scan_name}", job)
        return {"imported": str(dst)}

    @app.post("/api/process/{scan_name}/merge")
    def proc_merge(scan_name: str, laser_only: bool = False) -> Dict[str, Any]:
        scan_dir = scans_dir / scan_name
        if not scan_dir.exists():
            raise HTTPException(status_code=404, detail=f"Scan '{scan_name}' not found.")

        def job(emitter: EventEmitter) -> None:
            ai_candidates = [p for p in scan_dir.glob("ai_mesh.*")]
            if laser_only or not ai_candidates:
                summary = build_laser_only_result(cfg, scan_name, emitter=emitter)
            else:
                summary = merge_ai_with_laser(cfg, scan_name, ai_candidates[0], emitter=emitter)
            hub.emit("state", {
                "mode": "result",
                "current_scan": scan_name,
                "active_result": summary,
                "progress": 100.0,
                "status_text": "Done!",
            })
            emitter.emit("result_ready", result=summary)

        hub.start_background_job(f"merge:{scan_name}", job)
        return {"started": True}

    # -------------------------------------------------------------------------
    # Results & Visitor screen control
    # -------------------------------------------------------------------------
    @app.get("/api/results")
    def list_results() -> Dict[str, Any]:
        items: List[Dict[str, Any]] = []
        for d in sorted(scans_dir.iterdir(), reverse=True):
            if not d.is_dir():
                continue
            res_json = d / "result.json"
            summary: Dict[str, Any] = {}
            if res_json.exists():
                try:
                    summary = json.loads(res_json.read_text(encoding="utf-8"))
                except Exception:
                    summary = {}
            final_stl = d / "final.stl"
            laser_ply = d / "laser_all.ply"
            ai_only_ply = d / "ai_only.ply"
            kf_zip = d / "keyframes.zip"
            size_info = None
            if final_stl.exists():
                try:
                    size_info = measure_model(final_stl)
                except Exception:
                    size_info = None
            items.append(
                {
                    "name": d.name,
                    "has_laser": laser_ply.exists(),
                    "has_ai_only": ai_only_ply.exists(),
                    "has_final": final_stl.exists(),
                    "has_keyframes_zip": kf_zip.exists(),
                    "ai_used": summary.get("ai_used", False),
                    "laser_size_mm": summary.get("laser_size_mm"),
                    "final_size_mm": summary.get("final_size_mm")
                    or ([size_info["size_x_mm"], size_info["size_y_mm"], size_info["size_z_mm"]] if size_info else None),
                    "fit_error_mm": summary.get("fit_error_mm"),
                }
            )
        return {"results": items}

    @app.post("/api/visitor/show/{scan_name}")
    def show_on_visitor(scan_name: str) -> Dict[str, Any]:
        d = scans_dir / scan_name
        if not d.exists():
            raise HTTPException(status_code=404, detail=f"Scan '{scan_name}' not found.")
        res_json = d / "result.json"
        summary = json.loads(res_json.read_text(encoding="utf-8")) if res_json.exists() else {"scan_name": scan_name}
        hub.emit("state", {
            "mode": "result",
            "current_scan": scan_name,
            "active_result": summary,
            "status_text": "Done!",
        })
        hub.emit("result_ready", {"result": summary})
        return {"showing": scan_name}

    @app.post("/api/visitor/idle")
    def set_visitor_idle() -> Dict[str, Any]:
        hub.emit("state", {"mode": "idle", "status_text": "Ready"})
        return {"mode": "idle"}

    # -------------------------------------------------------------------------
    # Cloud quiz proxy. Tokens stay on the laptop and never reach the browser.
    # -------------------------------------------------------------------------
    @app.get("/api/quiz/sync/status")
    def quiz_sync_status() -> Dict[str, Any]:
        return quiz_sync.status()

    @app.post("/api/quiz/sync/refresh")
    def quiz_sync_refresh() -> Dict[str, Any]:
        return quiz_sync.refresh_once()

    @app.get("/api/quiz/claim/queue")
    def quiz_claim_queue() -> Dict[str, Any]:
        return {"items": redeem_queue.public_items(), **redeem_queue.summary()}

    @app.post("/api/quiz/claim/queue/flush")
    def quiz_claim_queue_flush() -> Dict[str, Any]:
        result = quiz_sync.flush_queue()
        result["items"] = redeem_queue.public_items()
        return result

    @app.post("/api/quiz/claim/queue/{queue_id}/dismiss")
    def quiz_claim_queue_dismiss(queue_id: str) -> Dict[str, Any]:
        try:
            redeem_queue.dismiss(queue_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Queued redeem not found.") from exc
        except RedeemQueueConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"ok": True, "items": redeem_queue.public_items(), **redeem_queue.summary()}

    @app.get("/api/quiz/cloud/health")
    def quiz_cloud_health() -> Any:
        try:
            return client_from_config(cfg).health()
        except QuizCloudError as exc:
            return _cloud_error_response(exc)

    @app.get("/api/quiz/cloud/leaderboard")
    def quiz_cloud_leaderboard(hour: Optional[str] = None) -> Any:
        if hour and not _HOUR_RE.fullmatch(hour):
            raise HTTPException(status_code=400, detail="A valid Colombo hour is required.")
        try:
            return client_from_config(cfg).leaderboard(hour)
        except QuizCloudError as exc:
            return _cloud_error_response(exc)

    @app.get("/api/quiz/cloud/draw/latest")
    def quiz_cloud_latest() -> Dict[str, Any]:
        return {"draw": hub.quiz_draw, "server_time": _now_iso()}

    @app.post("/api/quiz/cloud/draw")
    def quiz_cloud_draw(req: QuizDrawRequest) -> Any:
        if req.hour:
            _require_closed_hour(req.hour)
        try:
            data = client_from_config(cfg).draw(req.hour)
        except QuizCloudError as exc:
            _cache_existing_draw(hub, exc)
            return _cloud_error_response(exc)
        draw = public_draw(data)
        if draw:
            hub.emit("quiz_draw", {"draw": draw, "server_time": _now_iso()})
        return {"state": data.get("state"), "draw": draw, "server_time": _now_iso()}

    @app.post("/api/quiz/cloud/draw/redraw")
    def quiz_cloud_redraw(req: QuizRedrawRequest) -> Any:
        if redeem_queue.has_pending_hour(req.hour):
            raise HTTPException(
                status_code=409,
                detail="A redeem for this hour is queued. Send it before redrawing.",
            )
        _require_closed_hour(req.hour)
        try:
            data = client_from_config(cfg).redraw(req.hour, req.reason)
        except QuizCloudError as exc:
            _cache_existing_draw(hub, exc)
            return _cloud_error_response(exc)
        draw = public_draw(data)
        if draw:
            hub.emit("quiz_draw", {"draw": draw, "server_time": _now_iso()})
        return {"state": data.get("state"), "draw": draw, "server_time": _now_iso()}

    @app.post("/api/quiz/cloud/draw/replay")
    def quiz_cloud_replay() -> Any:
        if not hub.quiz_draw:
            raise HTTPException(status_code=404, detail="There is no cached draw to show.")
        hub.emit("quiz_draw", {"draw": hub.quiz_draw, "server_time": _now_iso()})
        return {"draw": hub.quiz_draw, "server_time": _now_iso()}

    @app.post("/api/quiz/cloud/claim/verify")
    def quiz_cloud_verify(req: QuizClaimVerifyRequest) -> Any:
        code = req.code.strip()
        if not code:
            raise HTTPException(status_code=400, detail="A claim code is required.")
        try:
            result = client_from_config(cfg).verify_claim(code)
            if result.get("valid") and result.get("redeemed"):
                hub.mark_claim_redeemed(str(result.get("hour") or ""), result.get("redeemed_at"))
            return result
        except QuizCloudError as exc:
            if exc.status == 0 or exc.status >= 500:
                result = quiz_sync_cache.verify(code)
                if result.get("valid") and result.get("redeemed"):
                    hub.mark_claim_redeemed(str(result.get("hour") or ""), result.get("redeemed_at"))
                return result
            return _cloud_error_response(exc)

    @app.post("/api/quiz/cloud/claim/redeem")
    def quiz_cloud_redeem(req: QuizClaimRedeemRequest) -> Any:
        code = req.code.strip()
        key = req.idempotency_key.strip()
        if not code:
            raise HTTPException(status_code=400, detail="A claim code is required.")
        if not _IDEMPOTENCY_RE.fullmatch(key):
            raise HTTPException(status_code=400, detail="A valid idempotency_key is required.")

        cached = quiz_sync_cache.verify(code)
        queued = redeem_queue.find_pending(code)
        if queued:
            if queued.get("idempotency_key") == key:
                return JSONResponse(
                    status_code=202,
                    content={
                        "queued": True,
                        "queue_id": queued.get("queue_id"),
                        "idempotency_key": key,
                        "detail": "Cloud offline. Redeem queued.",
                    },
                )
            raise HTTPException(status_code=409, detail="This claim code is already queued.")
        try:
            result = client_from_config(cfg).redeem_claim(code, key, redeemed_at=req.redeemed_at)
            if result.get("ok"):
                hub.mark_claim_redeemed(str(result.get("hour") or ""), result.get("redeemed_at"))
                quiz_sync_cache.mark_redeemed(code, str(result.get("redeemed_at") or ""))
            return result
        except QuizCloudError as exc:
            if exc.status == 0 or exc.status >= 500:
                if cached.get("redeemed"):
                    raise HTTPException(status_code=409, detail="The winner already redeemed the claim code.") from exc
                if cached.get("reason") in ("expired", "revoked", "redrawn"):
                    raise HTTPException(
                        status_code=409,
                        detail=f"The claim cannot be redeemed: {cached['reason']}.",
                    ) from exc
                if not cached.get("valid"):
                    raise HTTPException(
                        status_code=409,
                        detail="The code is not in the offline cache. Retry when online.",
                    ) from exc
                try:
                    item = redeem_queue.enqueue(
                        code,
                        key,
                        req.redeemed_at or quiz_sync_cache.corrected_now_iso(),
                        hour=cached.get("hour"),
                    )
                except RedeemQueueConflict as conflict:
                    raise HTTPException(status_code=409, detail=str(conflict)) from conflict
                return JSONResponse(
                    status_code=202,
                    content={
                        "queued": True,
                        "queue_id": item.get("queue_id"),
                        "idempotency_key": key,
                        "detail": "Cloud offline. Redeem queued.",
                    },
                )
            return _cloud_error_response(exc)

    # -------------------------------------------------------------------------
    # Quiz & local QR code PNG (generated offline via OpenCV QRCodeEncoder)
    # -------------------------------------------------------------------------
    @app.get("/api/quiz/questions")
    def quiz_questions() -> Dict[str, Any]:
        return hub.quiz.public_questions()

    @app.post("/api/quiz/submit")
    def quiz_submit(req: QuizSubmitRequest) -> Dict[str, Any]:
        try:
            result = hub.quiz.submit(req.nickname, req.answers, req.question_ids)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        hub.emit("quiz_leaderboard", {"leaderboard": result["leaderboard"]})
        return result

    @app.get("/api/quiz/leaderboard")
    def quiz_leaderboard() -> Dict[str, Any]:
        return {"leaderboard": hub.quiz.get_leaderboard()}

    @app.get("/api/quiz/qr.png")
    def quiz_qr_png() -> Response:
        net = get_network()
        url = net["quiz_url"]
        encoder = None
        if hasattr(cv2, "QRCodeEncoder_create"):
            encoder = cv2.QRCodeEncoder_create()
        elif hasattr(cv2, "QRCodeEncoder") and hasattr(cv2.QRCodeEncoder, "create"):
            encoder = cv2.QRCodeEncoder.create()

        if encoder is not None:
            qr = encoder.encode(url)
            qr_scaled = cv2.resize(qr, (260, 260), interpolation=cv2.INTER_NEAREST)
            qr_pad = cv2.copyMakeBorder(qr_scaled, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)
        else:
            qr_pad = np.full((292, 292), 255, dtype=np.uint8)
            cv2.putText(qr_pad, url, (10, 150), cv2.FONT_HERSHEY_SIMPLEX, 0.45, 0, 1)

        ok, buf = cv2.imencode(".png", qr_pad)
        if not ok:
            raise HTTPException(status_code=500, detail="Failed to encode QR PNG")
        return Response(content=buf.tobytes(), media_type="image/png")

    # -------------------------------------------------------------------------
    # Static file mounts (NO CDN: Three.js & UI served locally)
    # -------------------------------------------------------------------------
    three_dir = ROOT_DIR / "node_modules" / "three"
    if three_dir.exists():
        app.mount("/vendor/three", StaticFiles(directory=str(three_dir)), name="three")

    app.mount("/scans", StaticFiles(directory=str(scans_dir)), name="scans")

    for route_name, folder in (
        ("operator", ROOT_DIR / "frontend" / "operator"),
        ("visitor", ROOT_DIR / "frontend" / "visitor"),
        ("quiz", ROOT_DIR / "frontend" / "quiz"),
    ):
        if folder.exists():
            app.mount(f"/{route_name}", StaticFiles(directory=str(folder), html=True), name=route_name)

    @app.get("/")
    def root_redirect() -> RedirectResponse:
        return RedirectResponse(url="/operator/")

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the scanner FastAPI + WebSocket backend.")
    parser.add_argument("--host", default=None, help="Bind host (default from config.json: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=None, help="Bind port (default from config.json: 8000).")
    args = parser.parse_args()

    cfg = load_config()
    host = str(args.host or cfg["server"]["host"])
    port = int(args.port or cfg["server"]["port"])
    app = create_app(cfg)
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
