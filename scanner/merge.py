"""
scanner/merge.py

What it does:
  1) Merges an AI mesh onto true-millimetre laser points (laser_all.ply):
     - Computes initial scale from HEIGHT ratio (laser Z extent vs AI mesh
       extent along each candidate up-axis).
     - Tests 6 up-axis options x 24 azimuths (15 deg steps) = 144 starts;
       scores each by mean nearest-neighbour distance on ~2000 points (no ICP,
       no PCA).
     - Runs Open3D ICP WITH scaling on the best 5 starts and keeps the best fit.
     - Enforces quality gate: if fitness < 0.3, RMSE > 5.0 mm, or final scale
       differs from the initial height-based scale by more than +/-15%, rejects
       the AI mesh and falls back to laser-only with "low_confidence": true.
  2) Also provides build_laser_only_result() so scans finish cleanly offline.

How to run:
  python -m scanner.merge --help

Example commands:
  python -m scanner.merge --scan mug_test --ai scans/mug_test/ai_mesh.glb
  python -m scanner.merge --scan mug_test --laser-only
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import open3d as o3d
import trimesh

from scanner.common import (
    EventEmitter,
    ensure_runtime_dirs,
    load_config,
    load_ply_points,
    rotation_matrix_z,
)


def _up_axis_rotations() -> List[np.ndarray]:
    """
    Return the 6 proper (det = +1) rotation matrices aligning each of
    {+Z, -Z, +Y, -Y, +X, -X} onto table +Z.
    """
    return [
        np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64),   # +Z -> +Z
        np.array([[1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, -1.0]], dtype=np.float64), # -Z -> +Z
        np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]], dtype=np.float64),  # +Y -> +Z
        np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]], dtype=np.float64),  # -Y -> +Z
        np.array([[0.0, 0.0, -1.0], [0.0, 1.0, 0.0], [1.0, 0.0, 0.0]], dtype=np.float64),  # +X -> +Z
        np.array([[0.0, 0.0, 1.0], [0.0, 1.0, 0.0], [-1.0, 0.0, 0.0]], dtype=np.float64),  # -X -> +Z
    ]


def _load_trimesh(mesh_path: Path) -> trimesh.Trimesh:
    loaded = trimesh.load(str(mesh_path), force="mesh")
    if isinstance(loaded, trimesh.Scene):
        if not loaded.geometry:
            raise RuntimeError(f"Empty 3D scene in {mesh_path}")
        loaded = trimesh.util.concatenate(list(loaded.geometry.values()))
    if not isinstance(loaded, trimesh.Trimesh) or len(loaded.vertices) == 0:
        raise RuntimeError(f"Could not load valid mesh from {mesh_path}")
    return loaded


def _bbox_size_mm(points: np.ndarray) -> List[float]:
    if points.shape[0] == 0:
        return [0.0, 0.0, 0.0]
    mins = np.min(points, axis=0)
    maxs = np.max(points, axis=0)
    return [round(float(v), 2) for v in (maxs - mins)]


def merge_ai_with_laser(
    cfg: Dict[str, Any],
    scan_name: str,
    ai_mesh_path: Path,
    emitter: Optional[EventEmitter] = None,
) -> Dict[str, Any]:
    """Scale and align AI mesh onto laser_all.ply (mm) and export final.stl + final.ply."""
    emitter = emitter or EventEmitter()
    _, scans_dir = ensure_runtime_dirs(cfg)
    scan_dir = scans_dir / scan_name
    laser_ply = scan_dir / "laser_all.ply"
    if not laser_ply.exists():
        raise FileNotFoundError(
            f"Laser cloud not found at {laser_ply}. Run laser_scan.py first."
        )
    if not ai_mesh_path.exists():
        raise FileNotFoundError(f"AI mesh file not found at {ai_mesh_path}.")

    proc_cfg = cfg["processing"]
    sample_n = int(proc_cfg.get("icp_sample_points", 4000))
    max_corr_mm = float(proc_cfg.get("icp_max_correspondence_mm", 10.0))
    min_fitness = float(proc_cfg.get("ai_min_fitness", 0.3))
    max_rmse_mm = float(proc_cfg.get("ai_max_rmse_mm", 5.0))
    max_scale_diff_frac = float(proc_cfg.get("ai_max_scale_diff_frac", 0.15))

    laser_pts_mm, _ = load_ply_points(laser_ply)
    if laser_pts_mm.shape[0] < 50:
        raise RuntimeError(
            f"Laser cloud has too few points ({laser_pts_mm.shape[0]}) for alignment."
        )

    laser_z_min = float(np.min(laser_pts_mm[:, 2]))
    laser_z_max = float(np.max(laser_pts_mm[:, 2]))
    laser_height_mm = max(laser_z_max - laser_z_min, 1e-3)
    laser_center_xy = np.mean(laser_pts_mm[:, :2], axis=0)

    mesh = _load_trimesh(ai_mesh_path)
    ai_score_pts, _ = trimesh.sample.sample_surface(mesh, 2000)
    ai_score_pts = np.asarray(ai_score_pts, dtype=np.float64)

    ai_icp_pts, _ = trimesh.sample.sample_surface(mesh, sample_n)
    ai_icp_pts = np.asarray(ai_icp_pts, dtype=np.float64)

    target_pcd = o3d.geometry.PointCloud()
    target_pcd.points = o3d.utility.Vector3dVector(laser_pts_mm)

    # 1. Score 6 up-axis options x 24 azimuths (15 deg steps) = 144 starts
    # using height-ratio scaling and mean nearest-neighbour distance on ~2000 points.
    emitter.log("Scoring 144 initial orientations (6 up-axes x 24 azimuths) by height ratio...")
    starts: List[Tuple[float, np.ndarray, float]] = []
    up_rots = _up_axis_rotations()

    for up_idx, r_up in enumerate(up_rots):
        up_pts = ai_score_pts @ r_up.T
        ai_z_min = float(np.min(up_pts[:, 2]))
        ai_z_max = float(np.max(up_pts[:, 2]))
        ai_height = max(ai_z_max - ai_z_min, 1e-8)
        height_scale = laser_height_mm / ai_height

        for az_deg in range(0, 360, 15):
            r_cand = rotation_matrix_z(float(az_deg)) @ r_up
            rot_pts = ai_score_pts @ r_cand.T
            ai_xy_mean = np.mean(rot_pts[:, :2], axis=0)
            pre_offset = np.array(
                [
                    laser_center_xy[0] - ai_xy_mean[0] * height_scale,
                    laser_center_xy[1] - ai_xy_mean[1] * height_scale,
                    laser_z_min - ai_z_min * height_scale,
                ],
                dtype=np.float64,
            )
            init_pts = rot_pts * height_scale + pre_offset[None, :]

            src_2000 = o3d.geometry.PointCloud()
            src_2000.points = o3d.utility.Vector3dVector(init_pts)
            nn_dists = np.asarray(src_2000.compute_point_cloud_distance(target_pcd), dtype=np.float64)
            mean_nn_mm = float(np.mean(nn_dists))

            t_pre = np.eye(4, dtype=np.float64)
            t_pre[:3, :3] = r_cand * height_scale
            t_pre[:3, 3] = pre_offset
            starts.append((mean_nn_mm, t_pre, height_scale))

        emitter.emit(
            "progress",
            percent=round((up_idx + 1) / len(up_rots) * 40.0, 1),
            message=f"Initial orientation scan ({(up_idx + 1) * 24}/144)",
        )

    starts.sort(key=lambda item: item[0])
    top5 = starts[:5]

    # 2. Run full Open3D ICP WITH scaling on the best 5 starts
    emitter.log(
        f"Running full Open3D ICP with scaling on top 5 starts (best init NN = {top5[0][0]:.2f} mm)..."
    )
    est = o3d.pipelines.registration.TransformationEstimationPointToPoint(with_scaling=True)

    best_score = (-1.0, float("-inf"))
    best_transform = top5[0][1]
    best_fitness = 0.0
    best_rmse_mm = 999.0
    best_init_scale = top5[0][2]

    ai_icp_h = np.column_stack([ai_icp_pts, np.ones(ai_icp_pts.shape[0], dtype=np.float64)])

    for rank, (_, t_pre, init_scale) in enumerate(top5):
        init_icp_pts = (t_pre @ ai_icp_h.T).T[:, :3]
        src_pcd = o3d.geometry.PointCloud()
        src_pcd.points = o3d.utility.Vector3dVector(init_icp_pts)

        coarse = o3d.pipelines.registration.registration_icp(
            src_pcd,
            target_pcd,
            max_correspondence_distance=max_corr_mm * 3.0,
            init=np.eye(4),
            estimation_method=est,
            criteria=o3d.pipelines.registration.ICPConvergenceCriteria(max_iteration=50),
        )
        fine = o3d.pipelines.registration.registration_icp(
            src_pcd,
            target_pcd,
            max_correspondence_distance=max_corr_mm,
            init=coarse.transformation,
            estimation_method=est,
            criteria=o3d.pipelines.registration.ICPConvergenceCriteria(max_iteration=80),
        )

        score = (float(fine.fitness), -float(fine.inlier_rmse))
        if score > best_score and fine.fitness > 0.0:
            best_score = score
            best_fitness = float(fine.fitness)
            best_rmse_mm = float(fine.inlier_rmse)
            best_transform = fine.transformation @ t_pre
            best_init_scale = init_scale

        emitter.emit(
            "progress",
            percent=round(40.0 + ((rank + 1) / len(top5)) * 55.0, 1),
            message=f"ICP scaling refinement ({rank + 1}/5)",
        )

    final_scale = float(np.cbrt(abs(np.linalg.det(best_transform[:3, :3]))))
    scale_diff_frac = abs(final_scale - best_init_scale) / max(best_init_scale, 1e-8)

    # 3. Quality gate: reject poor AI alignments and fall back safely to laser-only
    gate_failures: List[str] = []
    if best_fitness < min_fitness:
        gate_failures.append(f"fitness {best_fitness:.3f} < {min_fitness}")
    if best_rmse_mm > max_rmse_mm:
        gate_failures.append(f"RMSE {best_rmse_mm:.2f} mm > {max_rmse_mm} mm")
    if scale_diff_frac > max_scale_diff_frac:
        gate_failures.append(
            f"scale drift {scale_diff_frac * 100.0:.1f}% > +/-{max_scale_diff_frac * 100.0:.0f}%"
        )

    if gate_failures:
        reason_str = ", ".join(gate_failures)
        emitter.log(
            f"AI fit failed quality gate ({reason_str}). Falling back to laser-only STL.",
            level="warn",
        )
        return build_laser_only_result(
            cfg,
            scan_name,
            emitter=emitter,
            low_confidence=True,
            gate_details={
                "reason": reason_str,
                "icp_fitness": round(best_fitness, 4),
                "fit_error_mm": round(best_rmse_mm, 3),
                "scale_diff_frac": round(scale_diff_frac, 4),
            },
        )

    # 4. Export verified true-size AI + laser mesh
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    verts_h = np.column_stack([verts, np.ones(verts.shape[0])])
    final_verts = (best_transform @ verts_h.T).T[:, :3]

    # Snap bottom of model cleanly onto z = 0 mm if very close to plate top
    z_min = float(np.min(final_verts[:, 2]))
    if -5.0 <= z_min <= 5.0:
        final_verts[:, 2] -= z_min

    final_mesh = trimesh.Trimesh(vertices=final_verts, faces=mesh.faces, process=True)
    final_mesh.fix_normals()

    final_stl = scan_dir / "final.stl"
    final_ply = scan_dir / "final.ply"
    ai_only_ply = scan_dir / "ai_only.ply"

    final_mesh.export(str(final_stl))
    final_mesh.export(str(final_ply))
    mesh.export(str(ai_only_ply))

    laser_size_mm = _bbox_size_mm(laser_pts_mm)
    final_size_mm = _bbox_size_mm(final_verts)

    summary = {
        "scan_name": scan_name,
        "ai_used": True,
        "low_confidence": False,
        "laser_size_mm": laser_size_mm,
        "final_size_mm": final_size_mm,
        "icp_fitness": round(best_fitness, 4),
        "fit_error_mm": round(best_rmse_mm, 3),
        "scale_diff_frac": round(scale_diff_frac, 4),
        "final_stl": str(final_stl),
        "final_ply": str(final_ply),
    }
    with (scan_dir / "result.json").open("w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    emitter.log(
        f"Merge complete! Laser size (mm): {laser_size_mm} | "
        f"Final size (mm): {final_size_mm} | Fit RMSE: {best_rmse_mm:.3f} mm (fitness {best_fitness:.2f})"
    )
    return summary


def build_laser_only_result(
    cfg: Dict[str, Any],
    scan_name: str,
    emitter: Optional[EventEmitter] = None,
    low_confidence: bool = False,
    gate_details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Create a printable final.stl and final.ply from laser_all.ply alone
    when internet/AI is unavailable or fails the alignment quality gate.
    """
    emitter = emitter or EventEmitter()
    _, scans_dir = ensure_runtime_dirs(cfg)
    scan_dir = scans_dir / scan_name
    laser_ply = scan_dir / "laser_all.ply"
    if not laser_ply.exists():
        raise FileNotFoundError(f"Laser cloud not found: {laser_ply}")

    pcd = o3d.io.read_point_cloud(str(laser_ply))
    pts = np.asarray(pcd.points, dtype=np.float64)
    if pts.shape[0] < 30:
        raise RuntimeError("Too few laser points to build laser-only STL.")

    pcd.estimate_normals(search_param=o3d.geometry.KDTreeSearchParamHybrid(radius=8.0, max_nn=30))
    pcd.orient_normals_consistent_tangent_plane(15)

    mesh_o3d, densities = o3d.geometry.TriangleMesh.create_from_point_cloud_poisson(pcd, depth=7)
    dens = np.asarray(densities)
    if dens.size > 0:
        mesh_o3d.remove_vertices_by_mask(dens < np.quantile(dens, 0.05))
    mesh_o3d.compute_vertex_normals()

    final_stl = scan_dir / "final.stl"
    final_ply = scan_dir / "final.ply"
    o3d.io.write_triangle_mesh(str(final_stl), mesh_o3d)
    o3d.io.write_triangle_mesh(str(final_ply), mesh_o3d)

    laser_size_mm = _bbox_size_mm(pts)
    summary: Dict[str, Any] = {
        "scan_name": scan_name,
        "ai_used": False,
        "low_confidence": bool(low_confidence),
        "laser_size_mm": laser_size_mm,
        "final_size_mm": laser_size_mm,
        "icp_fitness": gate_details.get("icp_fitness") if gate_details else None,
        "fit_error_mm": gate_details.get("fit_error_mm") if gate_details else None,
        "final_stl": str(final_stl),
        "final_ply": str(final_ply),
    }
    if gate_details and "reason" in gate_details:
        summary["low_confidence_reason"] = gate_details["reason"]

    with (scan_dir / "result.json").open("w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    emitter.log(
        f"Laser-only fallback complete! Saved {final_stl.name} | Size (mm): {laser_size_mm}"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Align & scale an AI mesh onto true-mm laser points and export final.stl."
    )
    parser.add_argument("--scan", required=True, help="Scan folder name inside scans/.")
    parser.add_argument("--ai", type=str, default=None, help="Path to AI mesh (.obj/.glb/.ply).")
    parser.add_argument(
        "--laser-only",
        action="store_true",
        help="Build final.stl from laser_all.ply alone (offline fallback).",
    )
    args = parser.parse_args()

    cfg = load_config()
    if args.laser_only:
        build_laser_only_result(cfg, args.scan)
    elif args.ai:
        merge_ai_with_laser(cfg, args.scan, Path(args.ai))
    else:
        parser.error("Provide either --ai <mesh_path> or --laser-only.")


if __name__ == "__main__":
    main()
