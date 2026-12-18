"""
tests/test_turntable.py

What it does:
  Tests the turntable scale (half-steps per plate revolution) without hardware:
  the fit from synthetic board poses with known slip, rejection of a flipped
  checkerboard pose, the manual one-revolution correction, and config saving.

How to run:
  python -m pytest tests/test_turntable.py
"""

from __future__ import annotations

import numpy as np
import pytest

from scanner.calibrate import estimate_turntable_scale
from scanner.common import load_config, manual_hspr_correction, save_config


HSPR = 57567.4124
AXIS = np.array([0.0, 0.0, 1.0])


def rotation_z(deg: float) -> np.ndarray:
    a = np.radians(deg)
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def synthetic_poses(slope: float, step_deg: float = 15.0) -> tuple[list[np.ndarray], list[float]]:
    angles = [float(a) for a in np.arange(0.0, 360.0, step_deg)]
    rotations = [rotation_z(a * slope) for a in angles]
    return rotations, angles


def test_fit_recovers_three_percent_slip() -> None:
    rotations, angles = synthetic_poses(0.97)
    result = estimate_turntable_scale(rotations, angles, AXIS, HSPR)

    assert "error" not in result
    assert result["slope"] == pytest.approx(0.97, abs=1e-9)
    assert result["measured_deg"] == pytest.approx(349.2, abs=1e-6)
    assert result["hspr_suggested"] == pytest.approx(HSPR / 0.97, rel=1e-9)
    assert result["pairs"] == 23
    assert result["rejected_pairs"] == 0


def test_flipped_pose_is_rejected() -> None:
    rotations, angles = synthetic_poses(0.97)
    rotations[8] = rotation_z(180.0) @ rotations[8]

    result = estimate_turntable_scale(rotations, angles, AXIS, HSPR)

    assert "error" not in result
    assert result["slope"] == pytest.approx(0.97, abs=1e-9)
    assert result["rejected_pairs"] >= 2
    assert result["pairs"] == 21


def test_not_enough_data_is_reported() -> None:
    rotations, angles = synthetic_poses(0.97, step_deg=15.0)
    result = estimate_turntable_scale(rotations[:4], angles[:4], AXIS, HSPR)

    assert "error" in result
    assert "not enough data" in result["error"]


def test_manual_ten_degrees_short_needs_more_steps() -> None:
    corrected = manual_hspr_correction(HSPR, 10.0)

    assert corrected == pytest.approx(HSPR * 360.0 / 350.0)
    assert corrected / HSPR == pytest.approx(1.0285714286, rel=1e-9)


def test_manual_overshoot_needs_fewer_steps() -> None:
    corrected = manual_hspr_correction(HSPR, -10.0)

    assert corrected == pytest.approx(HSPR * 360.0 / 370.0)
    assert corrected < HSPR


def test_config_round_trip(tmp_path) -> None:
    cfg = load_config()
    cfg["hardware"]["halfsteps_per_plate_rev"] = HSPR
    cfg["hardware"]["hspr_measured"] = False
    path = tmp_path / "config.json"

    save_config(cfg, path)
    loaded = load_config(path)

    assert loaded["hardware"]["halfsteps_per_plate_rev"] == pytest.approx(HSPR)
    assert loaded["hardware"]["hspr_measured"] is False
