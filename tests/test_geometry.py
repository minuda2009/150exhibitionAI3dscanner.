"""
tests/test_geometry.py

What it does:
  Tests the scanner's core 3D math without requiring ESP32 hardware:
    1. Builds a synthetic camera (known K, dist, R_table, t_table) and a
       synthetic vertical cylinder of known radius (25.0 mm) and height (60.0 mm).
    2. Renders synthetic dark + red laser stripe images across rotation steps,
       runs scanner.laser_scan.process_laser_frame(), and asserts measured
       cylinder radius matches 25.0 mm within 1.0 mm.
    3. Tests SVD plane fitting, ray-plane intersection, and rotation_sign = -1.
    4. Tests scanner.measure.measure_model() on sample_data/demo_cube.ply.

How to run:
  python -m unittest tests/test_geometry.py
"""

from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any, Dict

import cv2
import numpy as np

from scanner.common import (
    ROOT_DIR,
    fit_plane_svd,
    intersect_rays_with_plane,
    load_config,
)
from scanner.laser_scan import process_laser_frame
from scanner.measure import measure_model


def _normalize(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v)


def _build_synthetic_camera_and_laser() -> Dict[str, Any]:
    """
    Create exact ground-truth intrinsics, camera-to-table transform, and
    laser plane in camera coordinates.
    """
    img_w, img_h = 1024, 768
    k_mat = np.array(
        [
            [920.0, 0.0, img_w / 2.0],
            [0.0, 920.0, img_h / 2.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    dist_coeffs = np.zeros(5, dtype=np.float64)

    # Place camera at (0, -280, 110) mm in table frame looking at (0, 0, 35) mm
    cam_pos_table = np.array([0.0, -280.0, 110.0], dtype=np.float64)
    target_table = np.array([0.0, 0.0, 35.0], dtype=np.float64)
    cam_forward = _normalize(target_table - cam_pos_table)
    world_up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    cam_right = _normalize(np.cross(cam_forward, world_up))
    cam_down = _normalize(np.cross(cam_forward, cam_right))

    # World/table -> camera rotation & translation
    r_w2c = np.vstack([cam_right, cam_down, cam_forward])
    t_w2c = -r_w2c @ cam_pos_table

    # Camera -> table rotation & translation (matches calib/cam*.json schema)
    r_table = r_w2c.T
    t_table = cam_pos_table

    # Laser plane tilted 22 deg from camera-axis plane, passing through plate center
    laser_angle = np.deg2rad(22.0)
    normal_table = np.array([np.cos(laser_angle), np.sin(laser_angle), 0.0], dtype=np.float64)
    point_table = np.array([0.0, 0.0, 0.0], dtype=np.float64)

    point_cam_mm = r_w2c @ point_table + t_w2c
    normal_cam = r_w2c @ normal_table

    calib = {
        "cam_id": 2,
        "image_size": [img_w, img_h],
        "K": k_mat.tolist(),
        "dist": dist_coeffs.tolist(),
        "R_table": r_table.tolist(),
        "t_table": t_table.tolist(),
        "rotation_sign": 1,
        "laser_plane": {
            "point_cam_mm": point_cam_mm.tolist(),
            "normal_cam": normal_cam.tolist(),
        },
    }
    return {
        "calib": calib,
        "r_w2c": r_w2c,
        "t_w2c": t_w2c,
        "k_mat": k_mat,
        "dist": dist_coeffs,
        "laser_angle_rad": laser_angle,
        "img_w": img_w,
        "img_h": img_h,
    }


def _render_synthetic_cylinder_frame(
    rig: Dict[str, Any],
    radius_mm: float,
    z_min_mm: float,
    z_max_mm: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Render matching dark + laser images of a cylinder intersected by the laser plane."""
    h, w = rig["img_h"], rig["img_w"]
    dark_bgr = np.full((h, w, 3), 12, dtype=np.uint8)
    laser_img = dark_bgr.astype(np.float32)

    # Intersection of vertical cylinder x^2 + y^2 = R^2 with plane
    # x*cos(a) + y*sin(a) = 0 on the camera-facing side (y < 0):
    a = rig["laser_angle_rad"]
    x_hit = radius_mm * np.sin(a)
    y_hit = -radius_mm * np.cos(a)

    zs = np.linspace(z_min_mm, z_max_mm, 180)
    pts_table = np.column_stack(
        [np.full_like(zs, x_hit), np.full_like(zs, y_hit), zs]
    )

    rvec, _ = cv2.Rodrigues(rig["r_w2c"])
    proj, _ = cv2.projectPoints(pts_table, rvec, rig["t_w2c"], rig["k_mat"], rig["dist"])
    uv = proj.reshape(-1, 2)

    # Draw a sub-pixel Gaussian red stripe centered at the exact projected (u, v)
    y_min = max(0, int(np.floor(np.min(uv[:, 1]))))
    y_max = min(h - 1, int(np.ceil(np.max(uv[:, 1]))))
    for y in range(y_min, y_max + 1):
        idx = int(np.argmin(np.abs(uv[:, 1] - y)))
        if abs(uv[idx, 1] - y) > 1.5:
            continue
        u_exact = uv[idx, 0]
        x0 = max(0, int(np.floor(u_exact)) - 3)
        x1 = min(w, int(np.ceil(u_exact)) + 4)
        xs = np.arange(x0, x1, dtype=np.float32)
        profile = 235.0 * np.exp(-0.5 * ((xs - float(u_exact)) / 0.8) ** 2)
        laser_img[y, x0:x1, 2] = np.maximum(laser_img[y, x0:x1, 2], 12.0 + profile)

    return dark_bgr, np.clip(laser_img, 0, 255).astype(np.uint8)


class TestGeometryPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_config()

    def test_synthetic_cylinder_triangulation_within_1mm(self) -> None:
        rig = _build_synthetic_camera_and_laser()
        true_radius_mm = 25.0
        dark_bgr, laser_bgr = _render_synthetic_cylinder_frame(
            rig, radius_mm=true_radius_mm, z_min_mm=5.0, z_max_mm=65.0
        )

        all_pts = []
        for angle_deg in range(0, 360, 45):
            pts_mm = process_laser_frame(
                laser_bgr=laser_bgr,
                dark_bgr=dark_bgr,
                calib=rig["calib"],
                angle_deg=float(angle_deg),
                cfg=self.cfg,
                scan_axis="row",
                mask_u8=None,
            )
            self.assertGreater(pts_mm.shape[0], 20, f"Too few points at {angle_deg} deg")
            all_pts.append(pts_mm)

        cloud = np.vstack(all_pts)
        radii_mm = np.hypot(cloud[:, 0], cloud[:, 1])
        mean_radius_mm = float(np.mean(radii_mm))
        max_radial_err_mm = float(np.max(np.abs(radii_mm - true_radius_mm)))

        self.assertAlmostEqual(mean_radius_mm, true_radius_mm, delta=0.5)
        self.assertLess(max_radial_err_mm, 1.0)

        # Verify height spans close to [5, 65] mm
        z_span = float(np.max(cloud[:, 2]) - np.min(cloud[:, 2]))
        self.assertAlmostEqual(z_span, 60.0, delta=1.5)

    def test_rotation_sign_inverts_azimuth_cleanly(self) -> None:
        rig = _build_synthetic_camera_and_laser()
        dark_bgr, laser_bgr = _render_synthetic_cylinder_frame(
            rig, radius_mm=30.0, z_min_mm=10.0, z_max_mm=40.0
        )

        calib_pos = rig["calib"]
        calib_neg = {**rig["calib"], "rotation_sign": -1}

        pts_pos = process_laser_frame(laser_bgr, dark_bgr, calib_pos, angle_deg=90.0, cfg=self.cfg)
        pts_neg = process_laser_frame(laser_bgr, dark_bgr, calib_neg, angle_deg=90.0, cfg=self.cfg)

        self.assertGreater(pts_pos.shape[0], 10)
        self.assertEqual(pts_pos.shape, pts_neg.shape)
        # Reversing rotation_sign must keep the same cylinder radius (30.0 mm)
        self.assertAlmostEqual(float(np.mean(np.hypot(pts_neg[:, 0], pts_neg[:, 1]))), 30.0, delta=0.5)
        # Rotating +90 vs -90 puts a stripe at opposite sides (180 deg apart)
        mean_pos = np.mean(pts_pos[:, :2], axis=0)
        mean_neg = np.mean(pts_neg[:, :2], axis=0)
        self.assertAlmostEqual(float(np.linalg.norm(mean_pos + mean_neg)), 0.0, delta=0.5)

    def test_fit_plane_and_ray_intersection(self) -> None:
        # Plane z = 42.0 mm in 3D space
        rng = np.random.default_rng(7)
        xy = rng.uniform(-50.0, 50.0, size=(200, 2))
        pts = np.column_stack([xy, np.full(200, 42.0)])
        p0, normal, rms = fit_plane_svd(pts)
        self.assertLess(rms, 1e-6)
        self.assertAlmostEqual(abs(float(normal[2])), 1.0, delta=1e-6)

        origins = np.array([[0.0, 0.0, 0.0], [10.0, -5.0, 2.0]], dtype=np.float64)
        dirs = np.array([[0.0, 0.0, 1.0], _normalize(np.array([0.2, 0.1, 1.0]))], dtype=np.float64)
        hits, valid = intersect_rays_with_plane(origins, dirs, p0, normal)
        self.assertTrue(np.all(valid))
        self.assertAlmostEqual(float(hits[0, 2]), 42.0, delta=1e-5)
        self.assertAlmostEqual(float(hits[1, 2]), 42.0, delta=1e-5)

    def test_sample_demo_cube_under_2mb_and_50mm(self) -> None:
        demo_path = ROOT_DIR / self.cfg["paths"]["sample_ply"]
        if not demo_path.exists():
            self.skipTest(f"{demo_path} not present in workspace")
        size_bytes = demo_path.stat().st_size
        self.assertLess(size_bytes, 2 * 1024 * 1024)
        dims = measure_model(demo_path)
        self.assertAlmostEqual(dims["size_x_mm"], 50.0, delta=0.5)
        self.assertAlmostEqual(dims["size_y_mm"], 50.0, delta=0.5)
        self.assertAlmostEqual(dims["size_z_mm"], 50.0, delta=0.5)


if __name__ == "__main__":
    unittest.main()
