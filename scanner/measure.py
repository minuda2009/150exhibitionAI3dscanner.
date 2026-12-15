"""
scanner/measure.py

What it does:
  Prints the bounding-box size in millimetres (X, Y, Z, diagonal) of any
  .ply, .stl, or .obj file so the team can verify accuracy against a vernier
  caliper (e.g., 50 mm test cube).

How to run:
  python -m scanner.measure --help

Example commands:
  python -m scanner.measure scans/cube_test/final.stl
  python -m scanner.measure sample_data/demo_cube.ply
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict

import numpy as np
import open3d as o3d
import trimesh

from scanner.common import resolve_project_path


def measure_model(model_path: Path) -> Dict[str, Any]:
    """Return bounding-box measurements in mm for a .ply, .stl, or .obj file."""
    if not model_path.exists():
        raise FileNotFoundError(f"Model file not found: {model_path}")

    suffix = model_path.suffix.lower()
    pts: np.ndarray
    kind: str

    if suffix == ".ply":
        pcd = o3d.io.read_point_cloud(str(model_path))
        pts = np.asarray(pcd.points, dtype=np.float64)
        kind = "point_cloud"
        if pts.shape[0] == 0:
            mesh = trimesh.load(str(model_path), force="mesh")
            pts = np.asarray(mesh.vertices, dtype=np.float64)
            kind = "mesh"
    else:
        loaded = trimesh.load(str(model_path), force="mesh")
        if isinstance(loaded, trimesh.Scene):
            loaded = trimesh.util.concatenate(list(loaded.geometry.values()))
        pts = np.asarray(loaded.vertices, dtype=np.float64)
        kind = "mesh"

    if pts.shape[0] == 0:
        raise RuntimeError(f"Model contains 0 points/vertices: {model_path}")

    mins = np.min(pts, axis=0)
    maxs = np.max(pts, axis=0)
    dims = maxs - mins
    diag_mm = float(np.linalg.norm(dims))

    return {
        "file": str(model_path),
        "kind": kind,
        "count": int(pts.shape[0]),
        "size_x_mm": round(float(dims[0]), 2),
        "size_y_mm": round(float(dims[1]), 2),
        "size_z_mm": round(float(dims[2]), 2),
        "diagonal_mm": round(diag_mm, 2),
        "min_mm": [round(float(v), 2) for v in mins],
        "max_mm": [round(float(v), 2) for v in maxs],
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Measure bounding-box size in mm of a .ply, .stl, or .obj model."
    )
    parser.add_argument("path", help="Path to .ply, .stl, or .obj file.")
    parser.add_argument("--json", action="store_true", help="Output JSON format.")
    args = parser.parse_args()

    stats = measure_model(resolve_project_path(args.path))
    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        print(f"File       : {stats['file']} ({stats['kind']}, {stats['count']} pts)")
        print(
            f"Size (mm)  : X={stats['size_x_mm']:.2f} mm, "
            f"Y={stats['size_y_mm']:.2f} mm, "
            f"Z={stats['size_z_mm']:.2f} mm"
        )
        print(f"Diagonal   : {stats['diagonal_mm']:.2f} mm")


if __name__ == "__main__":
    main()
