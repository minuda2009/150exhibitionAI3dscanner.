"""
scanner/make_board.py

What it does:
  Generates an exact-scale A4 landscape printable PDF containing the
  calibration checkerboard defined in config.json (default: 9x6 inner corners,
  which is 10x7 squares of 25.0 mm each), plus a 100.0 mm verification scale bar.
  Uses pure-Python PDF vector graphics so no extra PDF libraries are required.

How to run:
  python -m scanner.make_board --help

Example commands:
  python -m scanner.make_board
  python -m scanner.make_board --out calib/my_board.pdf
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import List

from scanner.common import board_params, ensure_runtime_dirs, load_config, resolve_project_path

MM_TO_PT = 72.0 / 25.4
A4_LANDSCAPE_W_MM = 297.0
A4_LANDSCAPE_H_MM = 210.0


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_checkerboard_pdf(
    out_path: Path,
    inner_cols: int,
    inner_rows: int,
    square_mm: float,
) -> Path:
    """
    Write an exact-scale A4 landscape PDF with vector black squares.
    9x6 inner corners requires (9 + 1) x (6 + 1) = 10 x 7 squares.
    """
    num_squares_x = inner_cols + 1
    num_squares_y = inner_rows + 1
    board_w_mm = num_squares_x * square_mm
    board_h_mm = num_squares_y * square_mm

    if board_w_mm > A4_LANDSCAPE_W_MM - 10.0 or board_h_mm > A4_LANDSCAPE_H_MM - 20.0:
        raise ValueError(
            f"Checkerboard ({board_w_mm:.1f} x {board_h_mm:.1f} mm) is too large for A4 landscape "
            f"({A4_LANDSCAPE_W_MM} x {A4_LANDSCAPE_H_MM} mm)."
        )

    origin_x_mm = (A4_LANDSCAPE_W_MM - board_w_mm) / 2.0
    origin_y_mm = (A4_LANDSCAPE_H_MM - board_h_mm) / 2.0 + 4.0

    page_w_pt = A4_LANDSCAPE_W_MM * MM_TO_PT
    page_h_pt = A4_LANDSCAPE_H_MM * MM_TO_PT

    cmds: List[str] = []

    # Outer light border around the checkerboard
    bx = origin_x_mm * MM_TO_PT
    by = origin_y_mm * MM_TO_PT
    bw = board_w_mm * MM_TO_PT
    bh = board_h_mm * MM_TO_PT
    cmds.append("0.6 w 0.7 0.7 0.7 RG")
    cmds.append(f"{bx:.3f} {by:.3f} {bw:.3f} {bh:.3f} re S")

    # Draw alternating black squares at exact millimetre coordinates
    cmds.append("0 0 0 rg")
    sq_pt = square_mm * MM_TO_PT
    for row in range(num_squares_y):
        for col in range(num_squares_x):
            if (row + col) % 2 == 0:
                x_pt = (origin_x_mm + col * square_mm) * MM_TO_PT
                y_pt = (origin_y_mm + row * square_mm) * MM_TO_PT
                cmds.append(f"{x_pt:.3f} {y_pt:.3f} {sq_pt:.3f} {sq_pt:.3f} re f")

    # 100 mm verification ruler bar below the board
    ruler_x_mm = origin_x_mm
    ruler_y_mm = max(6.0, origin_y_mm - 9.0)
    rx = ruler_x_mm * MM_TO_PT
    ry = ruler_y_mm * MM_TO_PT
    rw = 100.0 * MM_TO_PT
    cmds.append("1.0 w 0 0 0 RG")
    cmds.append(f"{rx:.3f} {ry:.3f} m {rx + rw:.3f} {ry:.3f} l S")
    for tick_mm in (0.0, 50.0, 100.0):
        tx = (ruler_x_mm + tick_mm) * MM_TO_PT
        cmds.append(f"{tx:.3f} {ry - 3.0:.3f} m {tx:.3f} {ry + 3.0:.3f} l S")

    title = (
        f"3D Scanner Checkerboard: {inner_cols}x{inner_rows} inner corners | "
        f"{square_mm:.1f} mm squares | Print at 100% / Actual Size (NO Fit to Page)"
    )
    ruler_label = "100.0 mm check bar (verify with ruler after printing, then glue flat onto stiff card)"

    cmds.append("BT /F1 10 Tf 0 0 0 rg")
    cmds.append(f"{origin_x_mm * MM_TO_PT:.3f} {(origin_y_mm + board_h_mm + 4.0) * MM_TO_PT:.3f} Td ({_pdf_escape(title)}) Tj ET")
    cmds.append("BT /F1 9 Tf 0 0 0 rg")
    cmds.append(f"{(ruler_x_mm + 104.0) * MM_TO_PT:.3f} {(ruler_y_mm - 1.0) * MM_TO_PT:.3f} Td ({_pdf_escape(ruler_label)}) Tj ET")

    stream_bytes = ("\n".join(cmds) + "\n").encode("latin-1")

    # Assemble minimal valid PDF 1.4 document
    objects: List[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            f"3 0 obj\n<< /Type /Page /Parent 2 0 R "
            f"/MediaBox [0 0 {page_w_pt:.4f} {page_h_pt:.4f}] "
            f"/Resources << /Font << /F1 4 0 R >> >> "
            f"/Contents 5 0 R >>\nendobj\n"
        ).encode("latin-1"),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("latin-1")
            + stream_bytes
            + b"endstream\nendobj\n"
        ),
    ]

    pdf_chunks: List[bytes] = [b"%PDF-1.4\n"]
    offsets: List[int] = [0]
    for obj in objects:
        offsets.append(sum(len(c) for c in pdf_chunks))
        pdf_chunks.append(obj)

    xref_offset = sum(len(c) for c in pdf_chunks)
    xref_lines = [f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1")]
    for off in offsets[1:]:
        xref_lines.append(f"{off:010d} 00000 n \n".encode("latin-1"))

    trailer = (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n"
    ).encode("latin-1")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b"".join(pdf_chunks + xref_lines + [trailer]))
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate an exact-scale A4 printable PDF calibration checkerboard."
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Output PDF path (default: calib/checkerboard_9x6_25mm_A4.pdf).",
    )
    parser.add_argument(
        "--cam",
        type=int,
        default=None,
        help="Make the board for this camera (uses its 'board' override, e.g. the small "
        "bottom-camera board: --cam 3). Default: the main board.",
    )
    args = parser.parse_args()

    cfg = load_config()
    calib_dir, _ = ensure_runtime_dirs(cfg)
    cols, rows, sq_mm, _ = board_params(cfg, args.cam)

    out_path = (
        resolve_project_path(args.out)
        if args.out
        else calib_dir / f"checkerboard_{cols}x{rows}_{sq_mm:g}mm_A4.pdf"
    )
    saved = build_checkerboard_pdf(out_path, cols, rows, sq_mm)
    print(f"Saved exact-scale A4 checkerboard PDF to: {saved}")
    print("IMPORTANT: Print at 100% / Actual Size (turn OFF 'Fit to Page') and verify the 100 mm bar with a ruler.")


if __name__ == "__main__":
    main()
