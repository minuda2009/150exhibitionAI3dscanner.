"""
tests/test_glare_mask.py

What it does:
  Tests empty-plate glare masks: thresholding, dilation, per-camera/laser storage,
  scan filtering, coverage warnings, stale-mask warnings, and door refusal.

How to run:
  python -m pytest tests/test_glare_mask.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

import scanner.calibrate as calibrate
from scanner.calibrate import (
    build_glare_mask,
    calibrate_glare,
    capture_glare_frames,
    glare_coverage_percent,
    save_glare_mask,
)
from scanner.common import (
    EventEmitter,
    glare_mask_path,
    glare_meta_path,
    load_config,
    load_glare_mask,
)
from scanner.laser_scan import load_and_report_glare_mask, process_laser_frame
from tests.test_geometry import (
    _build_synthetic_camera_and_laser,
    _render_synthetic_cylinder_frame,
)


def _temp_cfg(tmp_path: Path) -> dict:
    cfg = load_config()
    cfg["paths"]["calib_dir"] = str(tmp_path / "calib")
    cfg["paths"]["scans_dir"] = str(tmp_path / "scans")
    cfg["paths"]["data_dir"] = str(tmp_path / "data")
    return cfg


def _events() -> tuple[EventEmitter, list[dict]]:
    logs: list[dict] = []
    emitter = EventEmitter(
        callback=lambda event_type, payload: logs.append({"type": event_type, **payload})
    )
    return emitter, logs


def test_glare_threshold_marks_bright_pixels() -> None:
    cfg = load_config()
    img = np.zeros((20, 20, 3), dtype=np.uint8)
    img[5:10, 5:10, 2] = 255

    mask = build_glare_mask(
        img, float(cfg["processing"]["laser_red_only_threshold"]), 0
    )

    assert mask[7, 7] == 255
    assert mask[0, 0] == 0


def test_glare_mask_dilates_configured_pixels() -> None:
    cfg = load_config()
    img = np.zeros((40, 40, 3), dtype=np.uint8)
    img[20, 20, 2] = 255

    mask = build_glare_mask(
        img,
        float(cfg["processing"]["laser_red_only_threshold"]),
        int(cfg["processing"]["mask_dilate_px"]),
    )

    assert np.count_nonzero(mask) > 1


def test_glare_masks_saved_per_camera_and_laser_with_timestamp(tmp_path: Path) -> None:
    cfg = _temp_cfg(tmp_path)
    calib_path = tmp_path / "calib" / "cam1.json"
    calib_path.parent.mkdir(parents=True)
    calib_path.write_text("{}", encoding="utf-8")
    mask = np.zeros((8, 8), dtype=np.uint8)
    mask[2:4, 2:4] = 255

    saved = save_glare_mask(cfg, 1, 1, mask, [Path("laser1_pose00.jpg")], 145.0, 14)

    assert saved == glare_mask_path(cfg, 1, 1)
    assert saved.exists()
    meta = json.loads(glare_meta_path(cfg, 1, 1).read_text(encoding="utf-8"))
    assert meta["camera_id"] == 1
    assert meta["laser_id"] == 1
    assert meta["calibrated_at"].endswith("+05:30")
    assert meta["threshold"] == 145.0
    assert meta["dilate_px"] == 14
    assert meta["masked_percent"] == 6.25
    assert meta["source_frames"] == ["laser1_pose00.jpg"]
    assert meta["calib_mtime_ns"] is not None


def test_scan_ignores_glare_masked_pixels() -> None:
    cfg = load_config()
    rig = _build_synthetic_camera_and_laser()
    dark_bgr, laser_bgr = _render_synthetic_cylinder_frame(
        rig, radius_mm=25.0, z_min_mm=5.0, z_max_mm=65.0
    )
    no_mask = process_laser_frame(
        laser_bgr=laser_bgr,
        dark_bgr=dark_bgr,
        calib=rig["calib"],
        angle_deg=0.0,
        cfg=cfg,
        scan_axis="row",
    )
    full_mask = np.full(laser_bgr.shape[:2], 255, dtype=np.uint8)
    masked = process_laser_frame(
        laser_bgr=laser_bgr,
        dark_bgr=dark_bgr,
        calib=rig["calib"],
        angle_deg=0.0,
        cfg=cfg,
        scan_axis="row",
        glare_mask_u8=full_mask,
    )

    assert no_mask.shape[0] > 0
    assert masked.shape[0] == 0


def test_glare_calibration_refuses_with_door_open(tmp_path: Path, monkeypatch) -> None:
    cfg = _temp_cfg(tmp_path)
    instances: list[object] = []

    class FakeHardware:
        def __init__(self, cfg):
            self.laser_calls = []
            self.all_off_called = False
            instances.append(self)

        def get_status(self):
            return SimpleNamespace(door_open=True)

        def set_laser(self, laser_id, on):
            self.laser_calls.append((laser_id, on))

        def all_off(self):
            self.all_off_called = True

    monkeypatch.setattr(calibrate, "HardwareClient", FakeHardware)

    with pytest.raises(RuntimeError, match="Door open"):
        capture_glare_frames(cfg, 1, [1], poses=1)

    assert instances[0].laser_calls == []
    assert instances[0].all_off_called is True


def test_glare_calibration_logs_coverage_and_warns_over_15(
    tmp_path: Path, monkeypatch
) -> None:
    cfg = _temp_cfg(tmp_path)
    frame = tmp_path / "white.jpg"
    cv2.imwrite(str(frame), np.full((20, 20, 3), 255, dtype=np.uint8))
    monkeypatch.setattr(
        calibrate,
        "capture_glare_frames",
        lambda *args, **kwargs: {1: [frame]},
    )
    emitter, logs = _events()

    calibrate_glare(cfg, [1], [1], poses=1, emitter=emitter)

    messages = [entry.get("message", "") for entry in logs]
    assert any("covers 100.0%" in message for message in messages)
    assert any("over 15%" in message for message in messages)


def test_missing_glare_mask_warns(tmp_path: Path) -> None:
    cfg = _temp_cfg(tmp_path)
    emitter, logs = _events()

    mask = load_and_report_glare_mask(cfg, 1, emitter)

    assert mask is None
    assert any("missing" in entry.get("message", "") for entry in logs)
    assert any(entry.get("level") == "warn" for entry in logs)


def test_stale_glare_mask_warns_after_recalibration(tmp_path: Path) -> None:
    cfg = _temp_cfg(tmp_path)
    calib_path = tmp_path / "calib" / "cam1.json"
    calib_path.parent.mkdir(parents=True)
    calib_path.write_text("{}", encoding="utf-8")
    mask = np.zeros((10, 10), dtype=np.uint8)
    save_glare_mask(cfg, 1, 1, mask, [Path("frame.jpg")], 145.0, 14)

    newer_ns = calib_path.stat().st_mtime_ns + 1_000_000_000
    os.utime(calib_path, ns=(newer_ns, newer_ns))
    emitter, logs = _events()

    load_and_report_glare_mask(cfg, 1, emitter)

    assert any("older than calib/cam1.json" in entry.get("message", "") for entry in logs)


def test_glare_reuses_existing_config_values() -> None:
    cfg = load_config()
    assert "glare_threshold" not in cfg["processing"]
    assert "glare_dilate_px" not in cfg["processing"]
    assert "laser_red_only_threshold" in cfg["processing"]
    assert "mask_dilate_px" in cfg["processing"]


def test_glare_coverage_percent() -> None:
    mask = np.zeros((10, 10), dtype=np.uint8)
    mask[:2, :] = 255
    assert glare_coverage_percent(mask) == 20.0
