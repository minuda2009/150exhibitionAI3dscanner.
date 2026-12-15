"""
scanner/pick_keyframes.py

What it does:
  Selects 8-16 evenly spaced photo-round images across cameras, applies the
  SAM 2 foreground masks onto a pure white background, crops tightly around
  the object with square padding, saves PNGs under scans/<name>/keyframes/,
  and bundles them into scans/<name>/keyframes.zip for Colab / cloud AI.

How to run:
  python -m scanner.pick_keyframes --help

Example commands:
  python -m scanner.pick_keyframes --scan mug_test
  python -m scanner.pick_keyframes --scan mug_test --count 12
"""

from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from scanner.common import EventEmitter, ensure_runtime_dirs, load_config
from scanner.mask import generate_masks, load_nearest_mask


def _extract_angle(filename: str) -> float:
    m = re.search(r"_(\d+(?:\.\d+)?)\.", filename)
    return float(m.group(1)) if m else 0.0


def _crop_and_white_bg(img_bgr: np.ndarray, mask_u8: Optional[np.ndarray]) -> np.ndarray:
    """Place masked object on white background and crop tightly to a square."""
    h, w = img_bgr.shape[:2]
    if mask_u8 is None:
        mask_u8 = np.full((h, w), 255, dtype=np.uint8)

    white = np.full_like(img_bgr, 255)
    fg = mask_u8 > 127
    composited = np.where(fg[:, :, None], img_bgr, white)

    ys, xs = np.where(fg)
    if len(xs) == 0 or len(ys) == 0:
        return composited

    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    bw = x1 - x0
    bh = y1 - y0
    side = int(round(max(bw, bh) * 1.18))
    cx = (x0 + x1) // 2
    cy = (y0 + y1) // 2

    canvas = np.full((side, side, 3), 255, dtype=np.uint8)
    sx0 = max(0, cx - side // 2)
    sy0 = max(0, cy - side // 2)
    sx1 = min(w, sx0 + side)
    sy1 = min(h, sy0 + side)

    dx0 = max(0, (side - (sx1 - sx0)) // 2)
    dy0 = max(0, (side - (sy1 - sy0)) // 2)
    crop = composited[sy0:sy1, sx0:sx1]
    canvas[dy0 : dy0 + crop.shape[0], dx0 : dx0 + crop.shape[1]] = crop
    return canvas


def pick_keyframes(
    cfg: Dict[str, Any],
    scan_name: str,
    target_count: Optional[int] = None,
    emitter: Optional[EventEmitter] = None,
) -> Tuple[List[Path], Path]:
    """Select 8-16 masked white-bg PNGs and write scans/<name>/keyframes.zip."""
    emitter = emitter or EventEmitter()
    _, scans_dir = ensure_runtime_dirs(cfg)
    scan_dir = scans_dir / scan_name
    if not scan_dir.exists():
        raise FileNotFoundError(f"Scan folder not found: {scan_dir}")

    proc_cfg = cfg["processing"]
    min_k = int(proc_cfg["keyframes_min_count"])
    max_k = int(proc_cfg["keyframes_max_count"])
    count = int(target_count if target_count is not None else proc_cfg["keyframes_target_count"])
    count = max(min_k, min(max_k, count))

    masks_root = scan_dir / "masks"
    if not masks_root.exists() or not any(masks_root.rglob("*.png")):
        emitter.log("Masks not found; generating SAM 2 masks first...")
        generate_masks(cfg, scan_name, emitter=emitter)

    # Collect photos across all cameras, preferring cam 2 (side) and cam 1 (top)
    # first and including cam 3 (bottom) so AI sees every side.
    per_cam: List[Tuple[int, List[Path]]] = []
    for cid in (2, 1, 3):
        cam_dir = scan_dir / f"cam{cid}"
        if cam_dir.exists():
            photos = sorted(cam_dir.glob("photo_*.jpg"))
            if photos:
                per_cam.append((cid, photos))

    if not per_cam:
        raise RuntimeError(f"No photo_*.jpg frames found in {scan_dir}")

    selected: List[Tuple[int, Path]] = []
    # Allocate evenly across available cameras
    per_cam_quota = max(1, count // len(per_cam))
    for cid, photos in per_cam:
        indices = np.linspace(0, len(photos) - 1, min(per_cam_quota, len(photos)), dtype=int)
        for idx in indices:
            selected.append((cid, photos[int(idx)]))

    # Fill remaining quota from side/top cameras if needed
    all_pool = [(cid, p) for cid, ps in per_cam for p in ps]
    used = {p for _, p in selected}
    for cid, p in all_pool:
        if len(selected) >= count:
            break
        if p not in used:
            selected.append((cid, p))
            used.add(p)

    selected = selected[:count]
    kf_dir = scan_dir / "keyframes"
    kf_dir.mkdir(parents=True, exist_ok=True)
    for old_png in kf_dir.glob("*.png"):
        old_png.unlink()

    png_paths: List[Path] = []
    for i, (cid, photo_path) in enumerate(selected):
        img = cv2.imread(str(photo_path))
        if img is None:
            continue
        ang = _extract_angle(photo_path.name)
        mask_u8 = load_nearest_mask(masks_root, cid, ang, dilate_px=0)
        clean_sq = _crop_and_white_bg(img, mask_u8)
        out_png = kf_dir / f"kf_{i:02d}_cam{cid}_{int(round(ang % 360.0)):03d}deg.png"
        cv2.imwrite(str(out_png), clean_sq)
        png_paths.append(out_png)

    zip_path = scan_dir / "keyframes.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in png_paths:
            zf.write(p, arcname=p.name)

    emitter.log(f"Saved {len(png_paths)} keyframes and {zip_path.name} in {scan_dir}")
    return png_paths, zip_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Select 8-16 masked white-background keyframes and build keyframes.zip."
    )
    parser.add_argument("--scan", required=True, help="Scan folder name inside scans/.")
    parser.add_argument("--count", type=int, default=None, help="Number of keyframes (8-16).")
    args = parser.parse_args()

    cfg = load_config()
    pick_keyframes(cfg, args.scan, target_count=args.count)


if __name__ == "__main__":
    main()
