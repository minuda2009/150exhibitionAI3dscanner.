"""
scanner/laser_scan.py

What it does:
  Reconstructs a 3D point cloud in millimetres from Round 1 laser frames:
    - Extracts sub-pixel laser line centers (laser - dark if available,
      otherwise red channel excess).
    - Applies dilated SAM 2 masks when present to drop acrylic reflections.
    - Converts pixels -> undistorted rays -> intersects calibrated laser plane
      -> transforms to table frame -> rotates back by step angle * rotation_sign.
    - Crops points below plate top (z < -0.5 mm), outside max_radius_mm, or
      above max_height_mm.
    - Runs Open3D statistical outlier removal and colors points by camera.
    - Outputs laser_cam1.ply, laser_cam2.ply, laser_cam3.ply, and laser_all.ply,
      while emitting batched points for live 3D display.

How to run:
  python -m scanner.laser_scan --help

Example commands:
  python -m scanner.laser_scan --scan mug_test
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
import open3d as o3d

from scanner.calibrate import extract_subpixel_laser_pixels, glare_coverage_percent
from scanner.common import (
    EventEmitter,
    ensure_runtime_dirs,
    get_camera_cfg,
    intersect_rays_with_plane,
    load_calib,
    load_config,
    pixels_to_camera_rays,
    rotation_matrix_z,
    save_calib,
    save_ply_points,
    glare_mask_is_stale,
    load_glare_mask,
)
from scanner.mask import load_nearest_mask


def _parse_step_and_angle(filename: str) -> Tuple[int, float]:
    m = re.search(r"_(\d+)_(\d+(?:\.\d+)?)\.", filename)
    if not m:
        raise ValueError(f"Cannot parse step/angle from filename: {filename}")
    return int(m.group(1)), float(m.group(2))


def process_laser_frame(
    laser_bgr: np.ndarray,
    dark_bgr: Optional[np.ndarray],
    calib: Dict[str, Any],
    angle_deg: float,
    cfg: Dict[str, Any],
    scan_axis: str = "row",
    mask_u8: Optional[np.ndarray] = None,
    glare_mask_u8: Optional[np.ndarray] = None,
) -> np.ndarray:
    """
    Triangulate one laser image into Nx3 object-frame 3D points (mm).
    Separated from disk I/O so tests/test_geometry.py can call it directly.
    """
    proc_cfg = cfg["processing"]
    scan_cfg = cfg["scan"]

    laser_xy = extract_subpixel_laser_pixels(
        laser_bgr=laser_bgr,
        dark_bgr=dark_bgr,
        diff_thresh=float(proc_cfg["laser_diff_threshold"]),
        red_only_thresh=float(proc_cfg["laser_red_only_threshold"]),
        scan_axis=scan_axis,
    )
    if laser_xy.shape[0] == 0:
        return np.empty((0, 3), dtype=np.float64)

    if glare_mask_u8 is not None and glare_mask_u8.shape[:2] == laser_bgr.shape[:2]:
        h, w = glare_mask_u8.shape[:2]
        ix = np.clip(np.round(laser_xy[:, 0]).astype(int), 0, w - 1)
        iy = np.clip(np.round(laser_xy[:, 1]).astype(int), 0, h - 1)
        laser_xy = laser_xy[glare_mask_u8[iy, ix] == 0]
        if laser_xy.shape[0] == 0:
            return np.empty((0, 3), dtype=np.float64)

    # Keep only laser pixels inside the dilated foreground mask when available.
    if mask_u8 is not None:
        h, w = mask_u8.shape[:2]
        ix = np.clip(np.round(laser_xy[:, 0]).astype(int), 0, w - 1)
        iy = np.clip(np.round(laser_xy[:, 1]).astype(int), 0, h - 1)
        keep_mask = mask_u8[iy, ix] > 0
        laser_xy = laser_xy[keep_mask]
        if laser_xy.shape[0] == 0:
            return np.empty((0, 3), dtype=np.float64)

    k_mat = np.asarray(calib["K"], dtype=np.float64)
    dist_coeffs = np.asarray(calib["dist"], dtype=np.float64)
    plane_pt_cam = np.asarray(calib["laser_plane"]["point_cam_mm"], dtype=np.float64)
    plane_normal_cam = np.asarray(calib["laser_plane"]["normal_cam"], dtype=np.float64)
    r_table = np.asarray(calib["R_table"], dtype=np.float64)
    t_table = np.asarray(calib["t_table"], dtype=np.float64)
    rotation_sign = int(calib.get("rotation_sign", 1))

    # 1. Pixel -> undistorted camera ray -> intersect calibrated laser plane -> cam coords (mm)
    ray_dirs = pixels_to_camera_rays(laser_xy, k_mat, dist_coeffs)
    ray_origins = np.zeros_like(ray_dirs)
    pts_cam_mm, _ = intersect_rays_with_plane(ray_origins, ray_dirs, plane_pt_cam, plane_normal_cam)
    if pts_cam_mm.shape[0] == 0:
        return np.empty((0, 3), dtype=np.float64)

    # 2. Camera coords -> table frame (origin = plate center top surface, +Z = up)
    pts_table_mm = (r_table @ pts_cam_mm.T).T + t_table[None, :]

    # 3. Crop below plate top (acrylic reflections), outside plate radius, and above max height
    min_z = float(scan_cfg["min_z_mm"])
    max_z = float(scan_cfg["max_height_mm"])
    max_r = float(scan_cfg["max_radius_mm"])
    radii_mm = np.hypot(pts_table_mm[:, 0], pts_table_mm[:, 1])
    in_bounds = (
        (pts_table_mm[:, 2] >= min_z)
        & (pts_table_mm[:, 2] <= max_z)
        & (radii_mm <= max_r)
    )
    pts_table_mm = pts_table_mm[in_bounds]
    if pts_table_mm.shape[0] == 0:
        return np.empty((0, 3), dtype=np.float64)

    # 4. Rotate back by step angle (accounting for detected rotation_sign)
    r_back = rotation_matrix_z(-rotation_sign * float(angle_deg))
    pts_obj_mm = (r_back @ pts_table_mm.T).T
    return pts_obj_mm


def load_and_report_glare_mask(
    cfg: Dict[str, Any], cam_id: int, emitter: EventEmitter
) -> Optional[np.ndarray]:
    """Load the camera/laser glare mask, log coverage, and warn when missing or stale."""
    mask = load_glare_mask(cfg, cam_id, cam_id)
    if mask is None:
        emitter.log(
            f"Cam {cam_id}: glare mask missing; acrylic glare may remain in the cloud.",
            level="warn",
        )
        return None
    pct = glare_coverage_percent(mask)
    emitter.log(f"Cam {cam_id}: glare mask covers {pct:.1f}% of pixels.")
    if pct > 15.0:
        emitter.log(
            f"Cam {cam_id}: glare mask covers {pct:.1f}% (over 15%). "
            "Recapture the empty plate if the plate or laser moved.",
            level="warn",
        )
    if glare_mask_is_stale(cfg, cam_id, cam_id):
        emitter.log(
            f"Cam {cam_id}: glare mask is older than calib/cam{cam_id}.json; "
            "recapture the empty plate.",
            level="warn",
        )
    return mask


def _clean_outliers(points_mm: np.ndarray, nb_neighbors: int, std_ratio: float) -> np.ndarray:
    if points_mm.shape[0] < nb_neighbors + 5:
        return points_mm
    pcd = o3d.geometry.PointCloud()
    pcd.points = o3d.utility.Vector3dVector(points_mm)
    cleaned, _ = pcd.remove_statistical_outlier(
        nb_neighbors=int(nb_neighbors), std_ratio=float(std_ratio)
    )
    return np.asarray(cleaned.points, dtype=np.float64)


def _yaw_score(ref_tree: Any, mov_pts: np.ndarray, yaw_deg: float, cap_mm: float) -> float:
    """Mean distance (capped) from rotated moving points to the reference cloud."""
    rotated = mov_pts @ rotation_matrix_z(yaw_deg).T
    dists, _ = ref_tree.query(rotated, k=1)
    return float(np.mean(np.minimum(dists, cap_mm)))


def _align_cameras_by_yaw(
    cfg: Dict[str, Any],
    per_cam: List[Tuple[int, Dict[str, Any], np.ndarray, np.ndarray, Path]],
    emitter: EventEmitter,
) -> None:
    """
    Rotate each camera's cloud about the turntable axis so it lines up with the reference
    camera (side camera if present). WHY: turntable calibration fixes each camera's axis and
    plate height exactly, but each camera picks its own "forward" direction, so the clouds can
    differ by a pure rotation about Z. The found offset is saved to that camera's calibration,
    so the next scan (and the live view) starts already aligned.
    """
    from scipy.spatial import cKDTree

    if len(per_cam) < 2:
        return
    ids = [pc[0] for pc in per_cam]
    ref_idx = ids.index(2) if 2 in ids else int(np.argmax([pc[2].shape[0] for pc in per_cam]))
    ref_pts = per_cam[ref_idx][2]
    rng = np.random.default_rng(0)
    ref_sample = ref_pts[rng.choice(len(ref_pts), min(4000, len(ref_pts)), replace=False)]
    tree = cKDTree(ref_sample)
    cap_mm = 5.0

    for i, (cid, calib, pts, cols, out_path) in enumerate(per_cam):
        if i == ref_idx or pts.shape[0] < 50:
            continue
        mov = pts[rng.choice(len(pts), min(3000, len(pts)), replace=False)]
        coarse = [(_yaw_score(tree, mov, a, cap_mm), a) for a in np.arange(0.0, 360.0, 2.0)]
        best_score, best_a = min(coarse)
        fine = [(_yaw_score(tree, mov, a, cap_mm), a) for a in np.arange(best_a - 2.0, best_a + 2.01, 0.25)]
        best_score, best_a = min(fine)
        zero_score = _yaw_score(tree, mov, 0.0, cap_mm)
        if best_score >= zero_score - 0.05:
            emitter.log(f"Cam {cid}: already aligned with cam{per_cam[ref_idx][0]} (no yaw change).")
            continue
        yaw = float(((best_a + 180.0) % 360.0) - 180.0)
        per_cam[i] = (cid, calib, pts @ rotation_matrix_z(yaw).T, cols, out_path)
        calib["yaw_offset_deg"] = float(((float(calib.get("yaw_offset_deg", 0.0)) + yaw + 180.0) % 360.0) - 180.0)
        save_calib(cfg, cid, calib)
        emitter.log(
            f"Cam {cid}: rotated {yaw:+.2f} deg about the turntable axis to match cam{per_cam[ref_idx][0]} "
            f"(mean gap {zero_score:.2f} -> {best_score:.2f} mm). Saved for future scans."
        )


def run_laser_scan(
    cfg: Dict[str, Any],
    scan_name: str,
    emitter: Optional[EventEmitter] = None,
) -> Path:
    """Process all laser frames of a scan into PLY clouds in millimetres."""
    emitter = emitter or EventEmitter()
    _, scans_dir = ensure_runtime_dirs(cfg)
    scan_dir = scans_dir / scan_name
    if not scan_dir.exists():
        raise FileNotFoundError(f"Scan folder not found: {scan_dir}")

    proc_cfg = cfg["processing"]
    dilate_px = int(proc_cfg["mask_dilate_px"])
    nb_neighbors = int(proc_cfg["outlier_nb_neighbors"])
    std_ratio = float(proc_cfg["outlier_std_ratio"])
    batch_size = int(proc_cfg["point_batch_size"])
    masks_root = scan_dir / "masks"
    use_masks = masks_root.exists()

    if use_masks:
        emitter.log("SAM 2 masks detected; applying dilated masks to filter acrylic reflections.")
    else:
        emitter.log("No SAM 2 masks found; using geometric bounds only to crop plate reflections.")

    # Load optional scan.json angle overrides if present.
    scan_meta: Dict[str, Any] = {}
    meta_path = scan_dir / "scan.json"
    if meta_path.exists():
        with meta_path.open("r", encoding="utf-8") as f:
            scan_meta = json.load(f)

    # Build camera worklist
    cam_jobs: List[Tuple[int, Dict[str, Any], Dict[str, Any], List[Path]]] = []
    total_frames = 0
    for cam_cfg in cfg["hardware"]["cameras"]:
        cid = int(cam_cfg["id"])
        cam_dir = scan_dir / f"cam{cid}"
        if not cam_dir.exists():
            continue
        frames = sorted(cam_dir.glob("laser_*.jpg"))
        if not frames:
            continue
        calib = load_calib(cfg, cid)
        if calib is None or "laser_plane" not in calib or "R_table" not in calib:
            emitter.log(
                f"Cam {cid} is missing full calibration (intrinsics/turntable/laser); skipping cam{cid}.",
                level="warn",
            )
            continue
        cam_jobs.append((cid, cam_cfg, calib, frames))
        total_frames += len(frames)

    if not cam_jobs:
        raise RuntimeError(
            "No calibrated cameras with laser frames found. "
            "Check calib/cam*.json and ensure scans/<name>/cam*/laser_*.jpg exist."
        )

    all_points_list: List[np.ndarray] = []
    all_colors_list: List[np.ndarray] = []
    per_cam: List[Tuple[int, Dict[str, Any], np.ndarray, np.ndarray, Path]] = []
    processed = 0

    for cid, cam_cfg, calib, frames in cam_jobs:
        cam_color = np.asarray(cam_cfg.get("color_rgb", [200, 200, 200]), dtype=np.float64)
        scan_axis = str(cam_cfg.get("laser_scan_axis", "row"))
        glare_mask = load_and_report_glare_mask(cfg, cid, emitter)
        cam_pts: List[np.ndarray] = []
        pending_batch: List[np.ndarray] = []

        for fpath in frames:
            step_idx, angle_deg = _parse_step_and_angle(fpath.name)
            dark_name = f"dark_{fpath.name[len('laser_'):]}"
            dark_path = fpath.parent / dark_name
            laser_bgr = cv2.imread(str(fpath))
            if laser_bgr is None:
                processed += 1
                continue
            dark_bgr = cv2.imread(str(dark_path)) if dark_path.exists() else None
            mask_u8 = (
                load_nearest_mask(masks_root, cid, angle_deg, dilate_px=dilate_px)
                if use_masks
                else None
            )

            pts_mm = process_laser_frame(
                laser_bgr=laser_bgr,
                dark_bgr=dark_bgr,
                calib=calib,
                angle_deg=angle_deg,
                cfg=cfg,
                scan_axis=scan_axis,
                mask_u8=mask_u8,
                glare_mask_u8=glare_mask,
            )
            if pts_mm.shape[0] > 0:
                # Each camera's table frame has its own "forward" (x) direction, so rotate by
                # this camera's stored yaw offset to put all cameras in one shared frame.
                yaw_deg = float(calib.get("yaw_offset_deg", 0.0))
                if yaw_deg:
                    pts_mm = pts_mm @ rotation_matrix_z(yaw_deg).T
                cam_pts.append(pts_mm)
                pending_batch.append(pts_mm)
                if sum(p.shape[0] for p in pending_batch) >= batch_size:
                    merged_b = np.vstack(pending_batch)
                    cols_b = np.tile(cam_color, (merged_b.shape[0], 1))
                    emitter.emit(
                        "points",
                        cam_id=cid,
                        points=np.round(merged_b, 2).tolist(),
                        colors=cols_b.astype(int).tolist(),
                    )
                    pending_batch.clear()

            processed += 1
            if processed % 10 == 0 or processed == total_frames:
                pct = (processed / total_frames) * 100.0
                emitter.emit(
                    "progress",
                    percent=round(pct, 1),
                    message=f"Laser triangulation {processed}/{total_frames} (cam{cid})",
                )

        if pending_batch:
            merged_b = np.vstack(pending_batch)
            cols_b = np.tile(cam_color, (merged_b.shape[0], 1))
            emitter.emit(
                "points",
                cam_id=cid,
                points=np.round(merged_b, 2).tolist(),
                colors=cols_b.astype(int).tolist(),
            )

        if cam_pts:
            raw_cam = np.vstack(cam_pts)
            clean_cam = _clean_outliers(raw_cam, nb_neighbors, std_ratio)
            cols_cam = np.tile(cam_color, (clean_cam.shape[0], 1))
            out_cam = scan_dir / f"laser_cam{cid}.ply"
            all_points_list.append(clean_cam)
            all_colors_list.append(cols_cam)
            per_cam.append((cid, calib, clean_cam, cols_cam, out_cam))
            emitter.log(
                f"Cam {cid}: {clean_cam.shape[0]} points saved to {out_cam.name} "
                f"(removed {raw_cam.shape[0] - clean_cam.shape[0]} outliers)."
            )
        else:
            emitter.log(f"Cam {cid}: 0 valid laser points extracted.", level="warn")

    if not all_points_list:
        raise RuntimeError(
            "Laser triangulation produced 0 points across all cameras. "
            "Verify calibration files and laser brightness in the images."
        )

    _align_cameras_by_yaw(cfg, per_cam, emitter)
    for _, _, pts_c, cols_c, out_c in per_cam:
        save_ply_points(out_c, pts_c, cols_c)
    merged_pts = np.vstack([pc[2] for pc in per_cam])
    merged_cols = np.vstack([pc[3] for pc in per_cam])
    out_all = scan_dir / "laser_all.ply"
    save_ply_points(out_all, merged_pts, merged_cols)
    emitter.log(f"Combined laser cloud saved: {out_all} ({merged_pts.shape[0]} points).")
    return out_all


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Triangulate laser-round images into true-mm PLY point clouds."
    )
    parser.add_argument("--scan", required=True, help="Scan folder name inside scans/.")
    args = parser.parse_args()

    cfg = load_config()
    run_laser_scan(cfg, args.scan)


if __name__ == "__main__":
    main()
