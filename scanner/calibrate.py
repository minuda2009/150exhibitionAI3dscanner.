"""
scanner/calibrate.py

What it does:
  Runs the 3-step calibration pipeline for each camera (1=top, 2=side, 3=bottom)
  and saves results to calib/cam<N>.json:
    1) intrinsics : ~20 checkerboard photos -> K, dist, reprojection RMS (px).
    2) turntable  : board lying on plate every 45 deg -> rotation axis, plate
                    top-surface origin, Z-up table frame, and rotation_sign.
                    Uses config board_face ("up" or "down") and board_thickness_mm.
    3) laser      : board at >= 3 poses/heights inside the laser line ->
                    laser pixels -> rays -> board plane -> SVD laser plane (mm).

How to run:
  python -m scanner.calibrate --help

Example commands:
  python -m scanner.calibrate intrinsics --cam 1 --capture --count 20
  python -m scanner.calibrate intrinsics --cam 1 --dir calib/raw/intrinsics/cam1
  python -m scanner.calibrate turntable --cam 1 --capture
  python -m scanner.calibrate laser --cam 1 --capture --poses 4
"""

from __future__ import annotations

import argparse
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

import cv2
import numpy as np

from scanner.common import (
    EventEmitter,
    HardwareClient,
    board_params,
    ensure_runtime_dirs,
    fit_plane_svd,
    calib_file_path,
    get_camera_cfg,
    glare_mask_path,
    glare_meta_path,
    intersect_rays_with_plane,
    load_calib,
    load_config,
    pixels_to_camera_rays,
    resolve_project_path,
    save_calib,
)


# =============================================================================
# Checkerboard & laser stripe detection helpers
# =============================================================================
def _board_object_points(cols: int, rows: int, square_mm: float) -> np.ndarray:
    """Return Nx3 float32 coordinates of inner checkerboard corners in board frame."""
    objp = np.zeros((rows * cols, 3), np.float32)
    grid = np.mgrid[0:cols, 0:rows].T.reshape(-1, 2)
    objp[:, :2] = grid * float(square_mm)
    return objp


def find_checkerboard_corners(
    image_bgr: np.ndarray,
    cols: int,
    rows: int,
) -> Optional[np.ndarray]:
    """Detect and sub-pixel refine checkerboard inner corners, or return None."""
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    flags = (
        cv2.CALIB_CB_ADAPTIVE_THRESH
        | cv2.CALIB_CB_NORMALIZE_IMAGE
        | cv2.CALIB_CB_FAST_CHECK
    )
    found, corners = cv2.findChessboardCorners(gray, (cols, rows), flags)
    if not found or corners is None:
        return None
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)
    refined = cv2.cornerSubPix(gray, corners, (11, 11), (-1, -1), criteria)
    return refined


def extract_subpixel_laser_pixels(
    laser_bgr: np.ndarray,
    dark_bgr: Optional[np.ndarray],
    diff_thresh: float,
    red_only_thresh: float,
    scan_axis: str = "row",
    roi_polygon: Optional[np.ndarray] = None,
) -> np.ndarray:
    """
    Find sub-pixel (x, y) coordinates of the red laser line center.
    Uses (laser - dark) red channel if dark frame is given; otherwise uses
    red excess (R - 0.5*(G+B)) above threshold.
    """
    if dark_bgr is not None:
        diff = laser_bgr.astype(np.float32) - dark_bgr.astype(np.float32)
        score = np.clip(diff[:, :, 2], 0.0, 255.0)
        thresh = float(diff_thresh)
    else:
        b, g, r = cv2.split(laser_bgr.astype(np.float32))
        score = np.clip(r - 0.5 * (g + b), 0.0, 255.0)
        # If image is very bright/saturated red, also allow raw red dominance.
        raw_r = np.where(r >= red_only_thresh, r - red_only_thresh + diff_thresh, 0.0)
        score = np.maximum(score, raw_r)
        thresh = float(diff_thresh)

    if roi_polygon is not None:
        mask = np.zeros(score.shape, dtype=np.uint8)
        cv2.fillConvexPoly(mask, roi_polygon.astype(np.int32), 255)
        score = np.where(mask > 0, score, 0.0)

    h, w = score.shape
    pixels_xy: List[Tuple[float, float]] = []

    if scan_axis == "col":
        for x in range(w):
            col_vals = score[:, x]
            peak_y = int(np.argmax(col_vals))
            if col_vals[peak_y] < thresh:
                continue
            y0 = max(0, peak_y - 2)
            y1 = min(h, peak_y + 3)
            weights = np.maximum(col_vals[y0:y1] - thresh * 0.5, 0.0)
            wsum = float(np.sum(weights))
            if wsum > 1e-6:
                ys = np.arange(y0, y1, dtype=np.float64)
                cy = float(np.sum(ys * weights) / wsum)
                pixels_xy.append((float(x), cy))
    else:
        for y in range(h):
            row_vals = score[y, :]
            peak_x = int(np.argmax(row_vals))
            if row_vals[peak_x] < thresh:
                continue
            x0 = max(0, peak_x - 2)
            x1 = min(w, peak_x + 3)
            weights = np.maximum(row_vals[x0:x1] - thresh * 0.5, 0.0)
            wsum = float(np.sum(weights))
            if wsum > 1e-6:
                xs = np.arange(x0, x1, dtype=np.float64)
                cx = float(np.sum(xs * weights) / wsum)
                pixels_xy.append((cx, float(y)))

    if not pixels_xy:
        return np.empty((0, 2), dtype=np.float64)
    return np.asarray(pixels_xy, dtype=np.float64)


GLARE_WARN_PERCENT = 15.0


# =============================================================================
# Empty-plate glare masks
# =============================================================================
def build_glare_mask(laser_bgr: np.ndarray, threshold: float, dilate_px: int) -> np.ndarray:
    """Return a 0/255 mask for bright laser reflection pixels, then dilate it."""
    red = laser_bgr[:, :, 2]
    mask = (red >= float(threshold)).astype(np.uint8) * 255
    if dilate_px > 0:
        k = 2 * int(dilate_px) + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        mask = cv2.dilate(mask, kernel, iterations=1)
    return mask


def glare_coverage_percent(mask: np.ndarray) -> float:
    if mask.size == 0:
        return 0.0
    return float(100.0 * np.count_nonzero(mask) / mask.size)


def _check_door_closed(client: HardwareClient) -> None:
    status = client.get_status()
    if status.door_open is None:
        raise RuntimeError("Door state unknown. Check the door sensor before glare calibration.")
    if status.door_open:
        raise RuntimeError("Door open. Close the door before glare calibration.")


def capture_glare_frames(
    cfg: Dict[str, Any],
    cam_id: int,
    laser_ids: Sequence[int],
    poses: int = 3,
    emitter: Optional[EventEmitter] = None,
) -> Dict[int, List[Path]]:
    """Capture empty-plate laser frames, one laser at a time, with all-off on exit."""
    emitter = emitter or EventEmitter()
    calib_dir, _ = ensure_runtime_dirs(cfg)
    out_dir = calib_dir / "raw" / "glare" / f"cam{cam_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    client = HardwareClient(cfg)
    frames: Dict[int, List[Path]] = {int(lid): [] for lid in laser_ids}
    poses = max(1, int(poses))

    try:
        _check_door_closed(client)
        for pose_idx in range(poses):
            for lid in laser_ids:
                _check_door_closed(client)
                client.set_laser(0, False)
                client.set_laser(int(lid), True)
                try:
                    time.sleep(0.2)
                    jpg = client.capture_jpeg(cam_id)
                finally:
                    client.set_laser(int(lid), False)
                path = out_dir / f"laser{int(lid)}_pose{pose_idx:02d}.jpg"
                path.write_bytes(jpg)
                frames[int(lid)].append(path)
                emitter.log(
                    f"Cam {cam_id} laser {lid}: captured glare frame {pose_idx + 1}/{poses}."
                )
            if pose_idx + 1 < poses:
                _check_door_closed(client)
                client.step_deg(360.0 / poses)
    finally:
        client.all_off()
    return frames


def save_glare_mask(
    cfg: Dict[str, Any],
    cam_id: int,
    laser_id: int,
    mask: np.ndarray,
    source_frames: Sequence[Path],
    threshold: float,
    dilate_px: int,
) -> Path:
    path = glare_mask_path(cfg, cam_id, laser_id)
    if not cv2.imwrite(str(path), mask):
        raise RuntimeError(f"Could not write glare mask: {path}")
    calib_path = calib_file_path(cfg, cam_id)
    meta = {
        "camera_id": int(cam_id),
        "laser_id": int(laser_id),
        "calibrated_at": datetime.now(ZoneInfo("Asia/Colombo")).isoformat(timespec="seconds"),
        "calib_file": str(calib_path),
        "calib_mtime_ns": calib_path.stat().st_mtime_ns if calib_path.exists() else None,
        "threshold": float(threshold),
        "dilate_px": int(dilate_px),
        "masked_percent": round(glare_coverage_percent(mask), 2),
        "source_frames": [p.name for p in source_frames],
    }
    glare_meta_path(cfg, cam_id, laser_id).write_text(
        json.dumps(meta, indent=2), encoding="utf-8"
    )
    return path


def calibrate_glare(
    cfg: Dict[str, Any],
    cam_ids: Sequence[int],
    laser_ids: Sequence[int],
    poses: int = 3,
    emitter: Optional[EventEmitter] = None,
) -> List[Path]:
    """Capture and save per-camera, per-laser empty-plate glare masks."""
    emitter = emitter or EventEmitter()
    threshold = float(cfg["processing"]["laser_red_only_threshold"])
    dilate_px = int(cfg["processing"]["mask_dilate_px"])
    saved: List[Path] = []

    for cam_id in cam_ids:
        frames_by_laser = capture_glare_frames(
            cfg, int(cam_id), laser_ids, poses=poses, emitter=emitter
        )
        for laser_id, frames in frames_by_laser.items():
            mask = np.zeros((1, 1), dtype=np.uint8)
            for frame_path in frames:
                img = cv2.imread(str(frame_path))
                if img is None:
                    emitter.log(f"Could not read glare frame: {frame_path}", level="warn")
                    continue
                one = build_glare_mask(img, threshold, dilate_px)
                if mask.shape != one.shape:
                    mask = np.zeros_like(one)
                mask = cv2.bitwise_or(mask, one)
            pct = glare_coverage_percent(mask)
            emitter.log(
                f"Cam {cam_id} laser {laser_id}: glare mask covers {pct:.1f}% of pixels."
            )
            if pct > GLARE_WARN_PERCENT:
                emitter.log(
                    f"Cam {cam_id} laser {laser_id}: glare mask covers {pct:.1f}% "
                    f"(over {GLARE_WARN_PERCENT:.0f}%). Check the plate and laser angle.",
                    level="warn",
                )
            saved.append(
                save_glare_mask(
                    cfg,
                    int(cam_id),
                    int(laser_id),
                    mask,
                    frames,
                    threshold,
                    dilate_px,
                )
            )
    return saved


def calibrate_intrinsics(
    cfg: Dict[str, Any],
    cam_id: int,
    image_paths: Sequence[Path],
    emitter: Optional[EventEmitter] = None,
) -> Dict[str, Any]:
    """Compute camera matrix K and distortion coefficients from board images."""
    emitter = emitter or EventEmitter()
    cal_cfg = cfg["calibration"]
    cols, rows, square_mm, _ = board_params(cfg, cam_id)
    min_imgs = int(cal_cfg["min_intrinsics_images"])

    objp = _board_object_points(cols, rows, square_mm)
    obj_points: List[np.ndarray] = []
    img_points: List[np.ndarray] = []
    img_size: Optional[Tuple[int, int]] = None

    for idx, p in enumerate(image_paths):
        img = cv2.imread(str(p))
        if img is None:
            emitter.log(f"Skipping unreadable image: {p}", level="warn")
            continue
        if img_size is None:
            img_size = (img.shape[1], img.shape[0])
        corners = find_checkerboard_corners(img, cols, rows)
        if corners is not None:
            obj_points.append(objp)
            img_points.append(corners)
        else:
            emitter.log(f"No {cols}x{rows} checkerboard found in {p.name}", level="warn")
        emitter.emit(
            "progress",
            percent=round((idx + 1) / max(1, len(image_paths)) * 100.0, 1),
            message=f"Scanning intrinsics images ({len(img_points)} valid)",
        )

    if len(img_points) < 5 or img_size is None:
        raise RuntimeError(
            f"Only {len(img_points)} valid checkerboard images found for cam{cam_id}. "
            f"Need at least 5 (recommended {min_imgs}). Ensure full 9x6 inner corners are sharp and visible."
        )
    if len(img_points) < min_imgs:
        emitter.log(
            f"Warning: {len(img_points)} valid images (< recommended {min_imgs}); accuracy may improve with more angles.",
            level="warn",
        )

    rms_px, k_mat, dist_coeffs, _, _ = cv2.calibrateCamera(
        obj_points, img_points, img_size, None, None
    )

    data = load_calib(cfg, cam_id) or {}
    data["cam_id"] = int(cam_id)
    data["image_size"] = [int(img_size[0]), int(img_size[1])]
    data["K"] = k_mat.tolist()
    data["dist"] = dist_coeffs.reshape(-1).tolist()
    errors = data.get("errors", {})
    errors["intrinsics_rms_px"] = round(float(rms_px), 4)
    errors["intrinsics_images_used"] = len(img_points)
    data["errors"] = errors

    saved = save_calib(cfg, cam_id, data)
    emitter.log(
        f"Cam {cam_id} intrinsics saved to {saved} | Reprojection RMS error = {rms_px:.3f} px ({len(img_points)} photos)"
    )
    return data


# =============================================================================
# 2. Turntable calibration
# =============================================================================
def _orient_up_normal(
    r_board2cam: np.ndarray,
    t_board2cam: np.ndarray,
    board_face: str,
) -> np.ndarray:
    """
    Return the unit plate +Z (UP) vector in camera frame.
    For a face-up board, the camera above the plate sees the front, so +Z_table
    points toward the camera (-t_board2cam). For a face-down board seen from
    below, +Z_table points away from the bottom camera.
    """
    n = r_board2cam[:, 2].astype(np.float64)
    n /= np.linalg.norm(n)
    toward_cam = -t_board2cam.reshape(3)
    dot_cam = float(np.dot(n, toward_cam))
    if board_face == "down":
        return n if dot_cam < 0.0 else -n
    return n if dot_cam > 0.0 else -n


def estimate_turntable_scale(
    pose_rotations: Sequence[np.ndarray],
    pose_angles: Sequence[float],
    axis_cam: np.ndarray,
    hspr_current: float,
    max_deviation_deg: float = 15.0,
    min_pairs: int = 5,
    min_total_commanded_deg: float = 300.0,
    max_gap_deg: float = 90.0,
) -> Dict[str, Any]:
    """
    Compare the commanded plate angle with the angle measured from the board poses.

    The board is fixed to the plate, so the relative rotation between two poses is a
    rotation about the turntable axis. The median ratio (measured / commanded) is the
    scale error: hspr_true = hspr_current / ratio. Pairs that disagree by more than
    max_deviation_deg are rejected, which catches the 180-degree corner-order flip on
    a symmetric checkerboard.
    """
    if len(pose_rotations) != len(pose_angles) or len(pose_angles) < 2:
        return {"error": "not enough data: need at least 2 poses"}

    order = np.argsort(np.asarray(pose_angles, dtype=np.float64))
    axis = np.asarray(axis_cam, dtype=np.float64)
    axis_norm = float(np.linalg.norm(axis))
    if axis_norm < 1e-9:
        return {"error": "not enough data: invalid turntable axis"}
    axis = axis / axis_norm

    ratios: List[float] = []
    residuals: List[Tuple[float, float]] = []
    rejected = 0
    total_commanded = 0.0

    for i in range(len(order) - 1):
        k0, k1 = int(order[i]), int(order[i + 1])
        commanded = float(pose_angles[k1]) - float(pose_angles[k0])
        if commanded <= 1e-3 or commanded > max_gap_deg:
            continue
        r0 = np.asarray(pose_rotations[k0], dtype=np.float64)
        r1 = np.asarray(pose_rotations[k1], dtype=np.float64)
        r_rel = r1 @ r0.T
        cos_a = float(np.clip((np.trace(r_rel) - 1.0) / 2.0, -1.0, 1.0))
        angle = float(np.degrees(np.arccos(cos_a)))
        rvec, _ = cv2.Rodrigues(r_rel)
        rot_axis = rvec.reshape(3)
        if float(np.linalg.norm(rot_axis)) < 1e-9:
            continue
        sign = 1.0 if float(np.dot(rot_axis, axis)) >= 0.0 else -1.0
        measured = sign * angle
        if abs(measured - commanded) > max_deviation_deg:
            rejected += 1
            continue
        ratios.append(measured / commanded)
        residuals.append((commanded, measured))
        total_commanded += commanded

    if len(ratios) < min_pairs or total_commanded < min_total_commanded_deg:
        return {
            "error": (
                f"not enough data: {len(ratios)} good pairs covering "
                f"{total_commanded:.0f} deg (need {min_pairs} pairs and "
                f"{min_total_commanded_deg:.0f} deg)"
            ),
            "pairs": len(ratios),
            "rejected_pairs": rejected,
            "total_commanded_deg": round(total_commanded, 1),
        }

    slope = float(np.median(ratios))
    if slope <= 0.0:
        return {"error": "not enough data: measured rotation is zero"}
    rms = float(
        np.sqrt(np.mean([(measured - slope * commanded) ** 2 for commanded, measured in residuals]))
    )
    return {
        "slope": slope,
        "measured_deg": 360.0 * slope,
        "correction_pct": 100.0 * (1.0 / slope - 1.0),
        "hspr_suggested": float(hspr_current) / slope,
        "pairs": len(ratios),
        "rejected_pairs": rejected,
        "total_commanded_deg": round(total_commanded, 1),
        "rms_deg": rms,
    }


def calibrate_turntable(
    cfg: Dict[str, Any],
    cam_id: int,
    image_angle_pairs: Sequence[Tuple[Path, float]],
    emitter: Optional[EventEmitter] = None,
) -> Dict[str, Any]:
    """
    Fit turntable rotation axis, plate centre on TOP surface (z=0), and
    rotation_sign (+1 or -1) from board photos taken around 360 degrees.
    """
    emitter = emitter or EventEmitter()
    calib = load_calib(cfg, cam_id)
    if calib is None or "K" not in calib:
        raise RuntimeError(
            f"Intrinsics not found for cam{cam_id}. Run intrinsics calibration first."
        )

    k_mat = np.asarray(calib["K"], dtype=np.float64)
    dist_coeffs = np.asarray(calib["dist"], dtype=np.float64)

    cal_cfg = cfg["calibration"]
    cols, rows, square_mm, board_thickness_mm = board_params(cfg, cam_id)
    cam_cfg = get_camera_cfg(cfg, cam_id)
    board_face = str(cam_cfg.get("board_face", "up")).lower()
    # Height of the board's lowest inner-corner row above the plate, used when the board
    # STANDS upright on the plate (side camera at 0 deg can't see a flat board).
    standing_first_row_mm = float(
        cam_cfg.get("standing_board_first_row_height_mm",
                    cal_cfg.get("standing_board_first_row_height_mm", 35.0))
    )

    objp = _board_object_points(cols, rows, square_mm)

    pose_normals: List[np.ndarray] = []
    pose_corners_cam: List[np.ndarray] = []
    pose_angles: List[float] = []

    accepted: List[Tuple[float, np.ndarray]] = []   # (angle_deg, rotation) of good poses
    for img_path, angle_deg in sorted(image_angle_pairs, key=lambda pa: float(pa[1])):
        img = cv2.imread(str(img_path))
        if img is None:
            emitter.log(f"Skipping unreadable image: {img_path}", level="warn")
            continue
        corners = find_checkerboard_corners(img, cols, rows)
        if corners is None:
            emitter.log(f"Board not detected at {angle_deg:.1f} deg ({img_path.name})", level="warn")
            continue

        # OpenCV may number the corners in reverse once the board has turned far in the
        # image. Turning the plate by d degrees turns the board by exactly d degrees, so keep
        # the corner order whose rotation from the NEAREST accepted photo matches d.
        # (Nearest, because for a flat board a 90 deg turn and a reversed order look alike.)
        ref = None
        if accepted:
            gaps = [abs(((float(angle_deg) - a) + 180.0) % 360.0 - 180.0) for a, _ in accepted]
            j = int(np.argmin(gaps))
            ref = (gaps[j], accepted[j][1])
        best = None
        for cand in (corners, corners[::-1].copy()):
            ok, rvec, tvec = cv2.solvePnP(objp, cand, k_mat, dist_coeffs)
            if not ok:
                continue
            r_c, _ = cv2.Rodrigues(rvec)
            if ref is None:
                diff = 0.0
            else:
                cos_a = (np.trace(ref[1].T @ r_c) - 1.0) / 2.0
                actual = float(np.degrees(np.arccos(np.clip(cos_a, -1.0, 1.0))))
                diff = abs(actual - ref[0])
            if best is None or diff < best[0]:
                best = (diff, r_c, tvec)
            if ref is None:
                break
        if best is None:
            continue
        _, r_b2c, tvec = best
        accepted.append((float(angle_deg), r_b2c))
        t_b2c = tvec.reshape(3)
        up_n = _orient_up_normal(r_b2c, t_b2c, board_face)
        pts_cam = (r_b2c @ objp.T).T + t_b2c[None, :]

        pose_normals.append(up_n)
        pose_corners_cam.append(pts_cam)
        pose_angles.append(float(angle_deg))

    if len(pose_corners_cam) < 4:
        raise RuntimeError(
            f"Need at least 4 valid turntable checkerboard photos for cam{cam_id}, got {len(pose_corners_cam)}. "
            "Check lighting and ensure the board stays visible throughout rotation."
        )

    # 1. Rotation axis from the corner TRAJECTORIES: while the plate turns, every board
    #    corner moves on a circle in a plane perpendicular to the axis. This works whether
    #    the board lies flat (top/bottom cameras) or stands upright (side camera).
    traj = np.stack(pose_corners_cam, axis=0)                 # (poses, corners, 3)
    centred = (traj - traj.mean(axis=0, keepdims=True)).reshape(-1, 3)
    _, _, vt = np.linalg.svd(centred, full_matrices=False)
    z_cam = vt[2] / np.linalg.norm(vt[2])
    # Choose the sign so +Z points UP. Cameras are mounted upright (image top = world up),
    # so world-up has a positive component along the camera's image-up direction (-Y_cam).
    image_up_cam = np.array([0.0, -1.0, 0.0])
    if bool(cam_cfg.get("image_upside_down", False)):
        image_up_cam = -image_up_cam
    if float(np.dot(z_cam, image_up_cam)) < 0.0:
        z_cam = -z_cam
    mean_board_normal = np.mean(np.vstack(pose_normals), axis=0)
    mean_board_normal /= np.linalg.norm(mean_board_normal)
    board_is_flat = abs(float(np.dot(mean_board_normal, z_cam))) > 0.9   # within ~25 deg

    # Build orthonormal 2D basis (u_cam, v_cam) perpendicular to z_cam with right-handed orientation.
    ref = np.array([1.0, 0.0, 0.0]) if abs(z_cam[0]) < 0.8 else np.array([0.0, 1.0, 0.0])
    u_cam = np.cross(ref, z_cam)
    u_cam /= np.linalg.norm(u_cam)
    v_cam = np.cross(z_cam, u_cam)
    v_cam /= np.linalg.norm(v_cam)

    # 2. Shared-center linear circle fit across all corners and poses.
    #    For each corner j, ||q_{k,j} - c||^2 is constant over k, eliminating R_j^2.
    num_poses = len(pose_corners_cam)
    num_corners = objp.shape[0]
    q_all = np.zeros((num_poses, num_corners, 2), dtype=np.float64)
    corner_heights = traj @ z_cam                              # (poses, corners)
    z_heights = corner_heights.mean(axis=1)

    for k, pts in enumerate(pose_corners_cam):
        q_all[k, :, 0] = pts @ u_cam
        q_all[k, :, 1] = pts @ v_cam

    a_rows: List[np.ndarray] = []
    b_rows: List[float] = []
    for j in range(num_corners):
        qj = q_all[:, j, :]
        q_mean = np.mean(qj, axis=0)
        sq = np.sum(qj ** 2, axis=1)
        sq_mean = float(np.mean(sq))
        for k in range(num_poses):
            a_rows.append(2.0 * (qj[k] - q_mean))
            b_rows.append(float(sq[k] - sq_mean))

    a_mat = np.asarray(a_rows, dtype=np.float64)
    b_vec = np.asarray(b_rows, dtype=np.float64)
    center_2d, _, _, _ = np.linalg.lstsq(a_mat, b_vec, rcond=None)

    # Measure radial consistency across poses as turntable fit error (mm).
    radii_per_corner = np.linalg.norm(q_all - center_2d[None, None, :], axis=2)
    radial_std_mm = float(np.mean(np.std(radii_per_corner, axis=0)))
    plane_std_mm = float(np.mean(np.std(corner_heights, axis=0)))

    # 3. Compute plate TOP surface origin (z_table = 0) in camera coords.
    if board_is_flat:
        h_board = float(np.mean(z_heights))
        h_plate_top = h_board - board_thickness_mm if board_face == "up" else h_board
        board_mode = f"flat ({board_face})"
    else:
        lowest_row_h = float(np.mean(np.min(corner_heights, axis=1)))
        h_plate_top = lowest_row_h - standing_first_row_mm
        board_mode = f"standing (lowest corner row {standing_first_row_mm:.1f} mm above plate)"
    origin_cam = center_2d[0] * u_cam + center_2d[1] * v_cam + h_plate_top * z_cam
    emitter.log(f"Cam {cam_id} turntable board detected as {board_mode}.")

    # 4. Detect rotation_sign (+1 = CCW around +Z_table as step angle increases, -1 = CW).
    order = np.argsort(pose_angles)
    signed_steps: List[float] = []
    for idx in range(len(order) - 1):
        k0, k1 = int(order[idx]), int(order[idx + 1])
        dtheta = pose_angles[k1] - pose_angles[k0]
        # Skip big gaps (e.g. the board was hidden from 45 to 300 deg): a turn of more
        # than 90 deg can look like a smaller turn the other way, giving the wrong sign.
        if dtheta <= 1e-3 or dtheta > 90.0:
            continue
        r0 = q_all[k0] - center_2d[None, :]
        r1 = q_all[k1] - center_2d[None, :]
        # 2D cross product in (u_cam, v_cam) equals dot(z_cam, r0_3d x r1_3d).
        cross_z = r0[:, 0] * r1[:, 1] - r0[:, 1] * r1[:, 0]
        dot_xy = r0[:, 0] * r1[:, 0] + r0[:, 1] * r1[:, 1]
        angles_deg = np.rad2deg(np.arctan2(cross_z, dot_xy))
        signed_steps.append(float(np.median(angles_deg)))

    if not signed_steps:
        raise RuntimeError(
            f"Cam {cam_id}: could not tell which way the plate turns (no two photos within 90 deg). "
            "Use smaller turntable steps or keep the board visible for longer."
        )
    rotation_sign = 1 if float(np.median(signed_steps)) >= 0.0 else -1

    # 5. Table frame transform: X_table = R_table @ X_cam + t_table
    r_table = np.vstack([u_cam, v_cam, z_cam]).astype(np.float64)
    t_table = (-r_table @ origin_cam).astype(np.float64)

    calib["board_face"] = board_face
    calib["R_table"] = r_table.tolist()
    calib["t_table"] = t_table.tolist()
    calib["rotation_sign"] = int(rotation_sign)

    hspr_current = float(cfg["hardware"].get("halfsteps_per_plate_rev", 0.0) or 0.0)
    calib["hspr_at_capture"] = hspr_current
    scale = estimate_turntable_scale(
        [rotation for _, rotation in accepted],
        [angle for angle, _ in accepted],
        z_cam,
        hspr_current,
    )
    scale["commanded_deg"] = 360.0
    scale["at"] = datetime.now().isoformat(timespec="seconds")
    calib["turntable_check"] = scale
    calib["turntable_stale"] = False
    if "error" in scale:
        emitter.log(f"Cam {cam_id} turntable scale check: {scale['error']}", level="warn")
    else:
        emitter.log(
            f"Cam {cam_id} turntable scale: commanded 360 deg, measured "
            f"{scale['measured_deg']:.1f} deg, correction {scale['correction_pct']:+.1f}% "
            f"({scale['pairs']} pairs, {scale['rejected_pairs']} rejected)"
        )
    errors = calib.get("errors", {})
    errors["turntable_radial_std_mm"] = round(radial_std_mm, 3)
    errors["turntable_plane_std_mm"] = round(plane_std_mm, 3)
    errors["turntable_poses_used"] = num_poses
    calib["errors"] = errors

    saved = save_calib(cfg, cam_id, calib)
    emitter.log(
        f"Cam {cam_id} turntable saved to {saved} | "
        f"radial std={radial_std_mm:.2f} mm, plane std={plane_std_mm:.2f} mm, "
        f"rotation_sign={rotation_sign:+d}"
    )
    return calib


# =============================================================================
# 3. Laser plane calibration
# =============================================================================
def calibrate_laser(
    cfg: Dict[str, Any],
    cam_id: int,
    frame_pairs: Sequence[Tuple[Path, Optional[Path]]],
    emitter: Optional[EventEmitter] = None,
) -> Dict[str, Any]:
    """
    Fit laser plane for cam_id from >= 3 checkerboard poses/heights inside
    the laser line. Each item in frame_pairs is (laser_img_path, dark_img_path).
    """
    emitter = emitter or EventEmitter()
    calib = load_calib(cfg, cam_id)
    if calib is None or "K" not in calib or "R_table" not in calib:
        raise RuntimeError(
            f"Intrinsics and turntable calibration are required before laser calibration for cam{cam_id}."
        )

    k_mat = np.asarray(calib["K"], dtype=np.float64)
    dist_coeffs = np.asarray(calib["dist"], dtype=np.float64)

    cal_cfg = cfg["calibration"]
    cols, rows, square_mm, _ = board_params(cfg, cam_id)
    diff_thresh = float(cal_cfg["laser_diff_threshold"])
    red_only_thresh = float(cal_cfg["laser_red_only_threshold"])
    min_pixels = int(cal_cfg["laser_min_pixels"])
    cam_cfg = get_camera_cfg(cfg, cam_id)
    scan_axis = str(cam_cfg.get("laser_scan_axis", "row"))

    objp = _board_object_points(cols, rows, square_mm)
    all_pts_cam_mm: List[np.ndarray] = []
    valid_poses = 0

    for idx, (laser_path, dark_path) in enumerate(frame_pairs):
        laser_bgr = cv2.imread(str(laser_path))
        if laser_bgr is None:
            emitter.log(f"Skipping unreadable laser image: {laser_path}", level="warn")
            continue
        dark_bgr = cv2.imread(str(dark_path)) if dark_path is not None else None

        # Detect checkerboard on dark image (with room/ambient light) or fallback to laser image.
        board_img = dark_bgr if dark_bgr is not None else laser_bgr
        corners = find_checkerboard_corners(board_img, cols, rows)
        if corners is None and dark_bgr is not None:
            corners = find_checkerboard_corners(laser_bgr, cols, rows)
        if corners is None:
            emitter.log(
                f"Pose {idx + 1}: checkerboard not found in {board_img.shape[:2]} image; skipped.",
                level="warn",
            )
            continue

        ok, rvec, tvec = cv2.solvePnP(objp, corners, k_mat, dist_coeffs)
        if not ok:
            continue
        r_b2c, _ = cv2.Rodrigues(rvec)
        p_board_cam = tvec.reshape(3).astype(np.float64)
        n_board_cam = r_b2c[:, 2].astype(np.float64)
        n_board_cam /= np.linalg.norm(n_board_cam)

        # Restrict laser pixels to the convex hull of detected corners so stray
        # reflections outside the checkerboard never corrupt the laser plane fit.
        hull = cv2.convexHull(corners.reshape(-1, 2))
        # Only subtract the reference photo if it was taken under the same lighting as the
        # laser photo. The wizard's board photo is taken with the LED lights ON, while the laser
        # photo is taken with them OFF; subtracting it would erase the laser over white squares.
        subtract_bgr = dark_bgr
        if dark_bgr is not None:
            gap = abs(float(np.mean(dark_bgr)) - float(np.mean(laser_bgr)))
            if gap > 15.0:
                subtract_bgr = None
        laser_xy = extract_subpixel_laser_pixels(
            laser_bgr=laser_bgr,
            dark_bgr=subtract_bgr,
            diff_thresh=diff_thresh,
            red_only_thresh=red_only_thresh,
            scan_axis=scan_axis,
            roi_polygon=hull,
        )
        if laser_xy.shape[0] < min_pixels:
            emitter.log(
                f"Pose {idx + 1}: only {laser_xy.shape[0]} laser pixels inside board (need >= {min_pixels}).",
                level="warn",
            )
            continue

        ray_dirs = pixels_to_camera_rays(laser_xy, k_mat, dist_coeffs)
        ray_origins = np.zeros_like(ray_dirs)
        pts_cam, _ = intersect_rays_with_plane(ray_origins, ray_dirs, p_board_cam, n_board_cam)
        if pts_cam.shape[0] < min_pixels:
            continue

        all_pts_cam_mm.append(pts_cam)
        valid_poses += 1
        emitter.log(f"Pose {idx + 1}: collected {pts_cam.shape[0]} laser points on board.")

    if valid_poses < 3:
        raise RuntimeError(
            f"Only {valid_poses} valid laser poses captured for cam{cam_id} (need >= 3 distinct heights/angles)."
        )

    pooled_pts = np.vstack(all_pts_cam_mm)
    plane_pt_cam, plane_normal_cam, rms_mm = fit_plane_svd(pooled_pts)

    calib["laser_plane"] = {
        "point_cam_mm": plane_pt_cam.tolist(),
        "normal_cam": plane_normal_cam.tolist(),
    }
    errors = calib.get("errors", {})
    errors["laser_rms_mm"] = round(float(rms_mm), 3)
    errors["laser_poses_used"] = valid_poses
    errors["laser_points_used"] = int(pooled_pts.shape[0])
    calib["errors"] = errors

    saved = save_calib(cfg, cam_id, calib)
    emitter.log(
        f"Cam {cam_id} laser plane saved to {saved} | "
        f"RMS error = {rms_mm:.3f} mm ({valid_poses} poses, {pooled_pts.shape[0]} pts)"
    )
    return calib


# =============================================================================
# Interactive hardware capture helpers (used by CLI --capture & Calibration Wizard)
# =============================================================================
def capture_intrinsics_interactive(
    cfg: Dict[str, Any],
    cam_id: int,
    count: int = 20,
    emitter: Optional[EventEmitter] = None,
) -> List[Path]:
    emitter = emitter or EventEmitter()
    calib_dir, _ = ensure_runtime_dirs(cfg)
    out_dir = calib_dir / "raw" / "intrinsics" / f"cam{cam_id}"
    out_dir.mkdir(parents=True, exist_ok=True)

    client = HardwareClient(cfg)
    client.set_laser(0, False)
    client.set_lights(True)
    client.unlock_camera(cam_id)
    time.sleep(float(cfg["scan"]["exposure_settle_s"]))
    client.lock_camera(cam_id)

    saved_paths: List[Path] = []
    try:
        for i in range(count):
            input(f"[Intrinsics Cam {cam_id}] Hold checkerboard at pose {i + 1}/{count} and press Enter...")
            jpg = client.capture_jpeg(cam_id)
            p = out_dir / f"board_{i:02d}.jpg"
            p.write_bytes(jpg)
            saved_paths.append(p)
            emitter.log(f"Captured {p.name}")
    finally:
        client.set_lights(False)
    return saved_paths


def capture_turntable_sweep(
    cfg: Dict[str, Any],
    cam_id: int,
    emitter: Optional[EventEmitter] = None,
) -> List[Tuple[Path, float]]:
    emitter = emitter or EventEmitter()
    calib_dir, _ = ensure_runtime_dirs(cfg)
    out_dir = calib_dir / "raw" / "turntable" / f"cam{cam_id}"
    out_dir.mkdir(parents=True, exist_ok=True)

    step_deg = float(cfg["calibration"]["turntable_step_deg"])
    steps = max(4, int(round(360.0 / step_deg)))

    client = HardwareClient(cfg)
    client.set_laser(0, False)
    client.set_lights(True)
    client.configure_turntable(float(cfg["hardware"]["halfsteps_per_plate_rev"]))
    client.unlock_camera(cam_id)
    time.sleep(float(cfg["scan"]["exposure_settle_s"]))
    client.lock_camera(cam_id)

    pairs: List[Tuple[Path, float]] = []
    target_deg = 0.0
    try:
        for idx in range(steps):
            jpg = client.capture_jpeg(cam_id)
            p = out_dir / f"tt_{idx:02d}_{target_deg:06.2f}.jpg"
            p.write_bytes(jpg)
            # Store the COMMANDED angle: the scale fit compares it with the angle
            # measured from the board poses. Storing the controller's own angle
            # would hide the slip and always report a 1.0 ratio.
            pairs.append((p, target_deg))
            emitter.emit("angle", angle_deg=target_deg)
            emitter.emit(
                "progress",
                percent=round((idx + 1) / steps * 100.0, 1),
                message=f"Turntable calibration photo {idx + 1}/{steps} ({target_deg:.1f} deg)",
            )
            if idx < steps - 1:
                target_deg += step_deg
                measured_deg = client.goto_deg(target_deg)
                if abs(measured_deg - target_deg) > 0.3:
                    emitter.log(
                        f"Turntable target {target_deg:.2f} deg but controller reports "
                        f"{measured_deg:.2f} deg. Check the O-ring drive.",
                        level="warn",
                    )
    finally:
        client.set_lights(False)
        client.release_motor()
    return pairs


def capture_laser_interactive(
    cfg: Dict[str, Any],
    cam_id: int,
    poses: int = 4,
    emitter: Optional[EventEmitter] = None,
) -> List[Tuple[Path, Optional[Path]]]:
    emitter = emitter or EventEmitter()
    calib_dir, _ = ensure_runtime_dirs(cfg)
    out_dir = calib_dir / "raw" / "laser" / f"cam{cam_id}"
    out_dir.mkdir(parents=True, exist_ok=True)

    cam_cfg = get_camera_cfg(cfg, cam_id)
    face_note = "FACE-DOWN on plate/spacers" if cam_cfg.get("board_face") == "down" else "angled/raised on plate"
    client = HardwareClient(cfg)
    pairs: List[Tuple[Path, Optional[Path]]] = []

    try:
        for i in range(poses):
            input(
                f"[Laser Cam {cam_id}] Place board ({face_note}) at pose/height {i + 1}/{poses} "
                "inside laser line, then press Enter..."
            )
            client.set_laser(0, False)
            client.set_lights(True)
            client.unlock_camera(cam_id)
            time.sleep(1.0)
            client.lock_camera(cam_id)
            dark_jpg = client.capture_jpeg(cam_id)
            dark_path = out_dir / f"pose_{i:02d}_board.jpg"
            dark_path.write_bytes(dark_jpg)

            client.set_lights(False)
            client.set_laser(cam_id, True)
            time.sleep(0.3)
            laser_jpg = client.capture_jpeg(cam_id)
            client.set_laser(cam_id, False)
            laser_path = out_dir / f"pose_{i:02d}_laser.jpg"
            laser_path.write_bytes(laser_jpg)

            pairs.append((laser_path, dark_path))
            emitter.log(f"Captured pose {i + 1}/{poses}: {laser_path.name}")
    finally:
        client.set_laser(0, False)
        client.set_lights(False)
    return pairs


# =============================================================================
# Folder loading helpers
# =============================================================================
def _load_sorted_images(folder: Path) -> List[Path]:
    exts = {".jpg", ".jpeg", ".png", ".bmp"}
    files = [p for p in sorted(folder.iterdir()) if p.is_file() and p.suffix.lower() in exts]
    if not files:
        raise FileNotFoundError(f"No images found in {folder}")
    return files


def _parse_turntable_folder(folder: Path, default_step_deg: float) -> List[Tuple[Path, float]]:
    imgs = _load_sorted_images(folder)
    pairs: List[Tuple[Path, float]] = []
    for idx, p in enumerate(imgs):
        m = re.search(r"_(\d+(?:\.\d+)?)\.", p.name)
        angle = float(m.group(1)) if m else idx * default_step_deg
        pairs.append((p, angle))
    return pairs


def _parse_laser_folder(folder: Path) -> List[Tuple[Path, Optional[Path]]]:
    lasers = sorted(folder.glob("*_laser.*"))
    if not lasers:
        raise FileNotFoundError(
            f"No '*_laser.*' images found in {folder}. "
            "Pair each pose as pose_00_laser.jpg and pose_00_board.jpg (or pose_00_dark.jpg)."
        )
    pairs: List[Tuple[Path, Optional[Path]]] = []
    for lp in lasers:
        stem_prefix = lp.name.rsplit("_laser", 1)[0]
        dark_cand = None
        for suffix in ("_board", "_dark"):
            matches = list(folder.glob(f"{stem_prefix}{suffix}.*"))
            if matches:
                dark_cand = matches[0]
                break
        pairs.append((lp, dark_cand))
    return pairs


# =============================================================================
# CLI entry point
# =============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Camera intrinsics, turntable frame, and laser plane calibration."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_int = sub.add_parser("intrinsics", help="Calibrate camera lens K and distortion.")
    p_int.add_argument("--cam", type=int, required=True, choices=[1, 2, 3])
    p_int.add_argument("--dir", type=str, default=None, help="Folder of saved board photos.")
    p_int.add_argument("--capture", action="store_true", help="Capture photos interactively from camera.")
    p_int.add_argument("--count", type=int, default=20, help="Number of photos to capture.")

    p_tt = sub.add_parser("turntable", help="Calibrate turntable axis, origin, and rotation sign.")
    p_tt.add_argument("--cam", type=int, required=True, choices=[1, 2, 3])
    p_tt.add_argument("--dir", type=str, default=None, help="Folder of turntable sweep photos.")
    p_tt.add_argument("--capture", action="store_true", help="Automatically rotate plate and capture.")

    p_las = sub.add_parser("laser", help="Calibrate laser plane via SVD from >= 3 board poses.")
    p_las.add_argument("--cam", type=int, required=True, choices=[1, 2, 3])
    p_las.add_argument("--dir", type=str, default=None, help="Folder with pose_*_laser/board images.")
    p_las.add_argument("--capture", action="store_true", help="Capture poses interactively from camera.")
    p_las.add_argument("--poses", type=int, default=4, help="Number of board poses/heights (>= 3).")

    p_glare = sub.add_parser("glare", help="Capture empty-plate glare masks per camera and laser.")
    p_glare.add_argument("--cam", type=int, choices=[1, 2, 3], default=None, help="Camera id (default: all).")
    p_glare.add_argument("--lasers", type=str, default="1,2,3", help="Comma-separated laser ids.")
    p_glare.add_argument("--poses", type=int, default=3, help="Frames per camera/laser.")

    args = parser.parse_args()
    cfg = load_config()
    calib_dir, _ = ensure_runtime_dirs(cfg)

    if args.cmd == "intrinsics":
        if args.capture:
            paths = capture_intrinsics_interactive(cfg, args.cam, count=args.count)
        else:
            folder = resolve_project_path(args.dir) if args.dir else calib_dir / "raw" / "intrinsics" / f"cam{args.cam}"
            paths = _load_sorted_images(folder)
        calibrate_intrinsics(cfg, args.cam, paths)

    elif args.cmd == "turntable":
        if args.capture:
            pairs = capture_turntable_sweep(cfg, args.cam)
        else:
            folder = resolve_project_path(args.dir) if args.dir else calib_dir / "raw" / "turntable" / f"cam{args.cam}"
            pairs = _parse_turntable_folder(folder, float(cfg["calibration"]["turntable_step_deg"]))
        calibrate_turntable(cfg, args.cam, pairs)

    elif args.cmd == "laser":
        if args.capture:
            pairs = capture_laser_interactive(cfg, args.cam, poses=args.poses)
        else:
            folder = resolve_project_path(args.dir) if args.dir else calib_dir / "raw" / "laser" / f"cam{args.cam}"
            pairs = _parse_laser_folder(folder)
        calibrate_laser(cfg, args.cam, pairs)

    elif args.cmd == "glare":
        cams = [args.cam] if args.cam else [1, 2, 3]
        lasers = [int(x) for x in str(args.lasers).split(",") if x.strip()]
        calibrate_glare(cfg, cams, lasers, poses=args.poses)


if __name__ == "__main__":
    main()
