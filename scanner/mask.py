"""
scanner/mask.py

What it does:
  Generates foreground object masks for photo-round images using SAM 2 tiny
  (ultralytics) on CPU with a box prompt from config.json (or image center).
  Saves binary PNG masks under scans/<name>/masks/cam<N>/ named by angle
  (mod 360 deg) so laser_scan.py can reuse the nearest mask to drop acrylic
  turntable reflections.

How to run:
  python -m scanner.mask --help

Example commands:
  python -m scanner.mask --scan mug_test
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from scanner.common import EventEmitter, ensure_runtime_dirs, load_config


def _extract_angle_from_name(filename: str) -> Optional[float]:
    m = re.search(r"_(\d+(?:\.\d+)?)\.", filename)
    return float(m.group(1)) if m else None


def _compute_box_prompt(width: int, height: int, box_frac: List[float]) -> List[int]:
    x1 = int(round(width * float(box_frac[0])))
    y1 = int(round(height * float(box_frac[1])))
    x2 = int(round(width * float(box_frac[2])))
    y2 = int(round(height * float(box_frac[3])))
    return [max(0, x1), max(0, y1), min(width - 1, x2), min(height - 1, y2)]


def generate_masks(
    cfg: Dict[str, Any],
    scan_name: str,
    emitter: Optional[EventEmitter] = None,
) -> Path:
    """Run SAM 2 tiny on CPU across all photo-round images of a scan."""
    emitter = emitter or EventEmitter()
    _, scans_dir = ensure_runtime_dirs(cfg)
    scan_dir = scans_dir / scan_name
    if not scan_dir.exists():
        raise FileNotFoundError(f"Scan folder not found: {scan_dir}")

    proc_cfg = cfg["processing"]
    model_name = str(proc_cfg["sam2_model"])
    box_frac = list(proc_cfg["sam2_box_frac"])
    masks_root = scan_dir / "masks"
    masks_root.mkdir(parents=True, exist_ok=True)

    photo_jobs: List[Tuple[int, Path, float]] = []
    for cam in cfg["hardware"]["cameras"]:
        cid = int(cam["id"])
        cam_dir = scan_dir / f"cam{cid}"
        if not cam_dir.exists():
            continue
        for p in sorted(cam_dir.glob("photo_*.jpg")):
            ang = _extract_angle_from_name(p.name)
            if ang is not None:
                photo_jobs.append((cid, p, ang % 360.0))

    if not photo_jobs:
        raise RuntimeError(
            f"No photo_*.jpg images found in {scan_dir}. Run Round 2 photo capture first."
        )

    try:
        from ultralytics import SAM
    except ImportError as exc:
        raise RuntimeError(
            "ultralytics is not installed. Run setup.bat or pip install ultralytics."
        ) from exc

    emitter.log(f"Loading SAM 2 model ({model_name}) on CPU...")
    try:
        model = SAM(model_name)
    except Exception as exc:
        raise RuntimeError(
            f"Could not load SAM 2 weights '{model_name}' ({exc}). "
            "If running offline for the first time, connect to internet once to cache sam2_t.pt."
        ) from exc

    total = len(photo_jobs)
    for idx, (cid, photo_path, angle_mod_deg) in enumerate(photo_jobs):
        img = cv2.imread(str(photo_path))
        if img is None:
            continue
        h, w = img.shape[:2]
        box = _compute_box_prompt(w, h, box_frac)

        results = model.predict(str(photo_path), bboxes=[box], device="cpu", verbose=False)
        mask_u8 = np.zeros((h, w), dtype=np.uint8)
        if results and results[0].masks is not None and len(results[0].masks.data) > 0:
            raw = results[0].masks.data[0].cpu().numpy()
            if raw.shape != (h, w):
                raw = cv2.resize(raw.astype(np.float32), (w, h), interpolation=cv2.INTER_NEAREST)
            mask_u8 = np.where(raw > 0.5, 255, 0).astype(np.uint8)
        else:
            # Fallback to box prompt region if SAM returned empty mask.
            mask_u8[box[1] : box[3], box[0] : box[2]] = 255

        out_dir = masks_root / f"cam{cid}"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"mask_{angle_mod_deg:06.2f}.png"
        cv2.imwrite(str(out_path), mask_u8)

        pct = (idx + 1) / total * 100.0
        emitter.emit(
            "progress",
            percent=round(pct, 1),
            message=f"Masking photo {idx + 1}/{total} (cam{cid} @ {angle_mod_deg:.1f} deg)",
        )

    emitter.log(f"SAM 2 masking complete: {total} masks saved in {masks_root}")
    return masks_root


def load_nearest_mask(
    masks_root: Path,
    cam_id: int,
    angle_deg: float,
    dilate_px: int = 0,
) -> Optional[np.ndarray]:
    """Return nearest-angle binary mask (0/255) for cam_id, optionally dilated."""
    cam_mask_dir = masks_root / f"cam{cam_id}"
    if not cam_mask_dir.exists():
        return None
    candidates = sorted(cam_mask_dir.glob("mask_*.png"))
    if not candidates:
        return None

    target = angle_deg % 360.0
    best_path: Optional[Path] = None
    best_diff = 999.0
    for p in candidates:
        ang = _extract_angle_from_name(p.name)
        if ang is None:
            continue
        diff = abs(ang - target)
        circ_diff = min(diff, 360.0 - diff)
        if circ_diff < best_diff:
            best_diff = circ_diff
            best_path = p

    if best_path is None:
        return None
    mask = cv2.imread(str(best_path), cv2.IMREAD_GRAYSCALE)
    if mask is None:
        return None
    if dilate_px > 0:
        k = 2 * int(dilate_px) + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        mask = cv2.dilate(mask, kernel)
    return mask


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate SAM 2 tiny foreground masks for a scan's photo round."
    )
    parser.add_argument("--scan", required=True, help="Scan folder name inside scans/.")
    args = parser.parse_args()

    cfg = load_config()
    generate_masks(cfg, args.scan)


if __name__ == "__main__":
    main()
