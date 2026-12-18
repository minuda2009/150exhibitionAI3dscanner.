"""
tests/virtual_scanner.py

What it does:
  A "virtual scanner" for checking the maths without any hardware. It draws the exact
  pictures the three cameras would see (checkerboards for calibration, laser lines on a
  60 x 40 x 50 mm box), runs the REAL calibration and laser-scan code on them, and
  compares the results with the known true answer.
  Everything is written to a temporary folder, so your real calib/ and scans/ are untouched.

How to run (from the project folder, takes 1-3 minutes):
  .venv/Scripts/python.exe -m tests.virtual_scanner

What good looks like:
  axis errors well under 0.5 deg, origin errors around 1 mm, laser RMS under 0.5 mm,
  scan surface error mean under 0.5 mm, yaw offsets near -120 / 0 / +120 deg.
"""
import sys
import types
from pathlib import Path

import cv2
import numpy as np

try:
    import ultralytics  # noqa: F401  (only needed for SAM 2 masks, not used here)
except ImportError:
    sys.modules["ultralytics"] = types.ModuleType("ultralytics")
from scanner.calibrate import calibrate_intrinsics, calibrate_laser, calibrate_turntable
from scanner.common import board_params, load_calib, load_config
from scanner.laser_scan import run_laser_scan

W, H = 1024, 768
K = np.array([[900.0, 0, 512], [0, 900.0, 384], [0, 0, 1]])
RNG = np.random.default_rng(3)
import tempfile

cfg = load_config()
TMP = Path(tempfile.mkdtemp(prefix="virtual_scanner_"))
cfg["paths"]["calib_dir"] = str(TMP / "calib")      # never touch the real calib/
cfg["paths"]["scans_dir"] = str(TMP / "scans")      # never touch the real scans/
SCANS = TMP / "scans"
OUT = TMP / "renders"
OUT.mkdir()
print(f"Working in temporary folder: {TMP}")


def rz(deg):
    a = np.radians(deg)
    return np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1.0]])


def look_at(cam_pos, target):
    """World(table)->camera rotation for an upright camera (image up = world up)."""
    f = target - cam_pos
    f /= np.linalg.norm(f)
    right = np.cross(f, [0, 0, 1.0])
    right /= np.linalg.norm(right)
    down = np.cross(f, right)
    return np.vstack([right, down, f])  # rows = camera x, y, z in world


CAMS = {}
for cid, elev, az, dist, tgt_z in [(1, 38.0, 0.0, 330.0, 30.0), (2, 0.0, 120.0, 300.0, 70.0), (3, -32.0, 240.0, 260.0, 0.0)]:
    a, e = np.radians(az), np.radians(elev)
    target = np.array([0.0, 0.0, tgt_z])
    pos = target + dist * np.array([np.cos(e) * np.cos(a), np.cos(e) * np.sin(a), np.sin(e)])
    CAMS[cid] = (look_at(pos, target), pos)
LASER_AZ = {1: 25.0, 2: 145.0, 3: 265.0}   # each laser plane contains the turntable axis


def laser_plane(cid):
    a = np.radians(LASER_AZ[cid])
    n = np.array([-np.sin(a), np.cos(a), 0.0])
    return n, 0.0   # n.X + d = 0 (table frame)


def project(cid, pts_w):
    R, C = CAMS[cid]
    pc = (pts_w - C) @ R.T
    ok = pc[:, 2] > 1
    uv = (pc @ K.T)
    uv = uv[:, :2] / uv[:, 2:3]
    return uv, ok, pc


def render_board(cid, board_to_world, cols, rows, sq, lit=True):
    """Draw a checkerboard with a white border; board_to_world maps (x,y,0)->world."""
    img = np.full((H, W, 3), 60 if lit else 6, np.uint8)
    white = 235 if lit else 12
    black = 25 if lit else 4
    # white backing board (2 squares margin)
    m = 2 * sq
    corners = np.array([[-sq - m, -sq - m], [cols * sq + m, -sq - m], [cols * sq + m, rows * sq + m], [-sq - m, rows * sq + m]])
    poly, ok, _ = project(cid, board_to_world(np.c_[corners, np.zeros(4)]))
    if not ok.all():
        return img
    # one-sided board: the printed face is the side the board's -z normal points to
    o3 = board_to_world(np.zeros((1, 3)))[0]
    nz = board_to_world(np.array([[0, 0, 1.0]]))[0] - o3
    if np.dot(nz, CAMS[cid][1] - o3) <= 0:
        return img
    cv2.fillPoly(img, [np.round(poly * 8).astype(np.int32)], (white,) * 3, cv2.LINE_AA, shift=3)
    for i in range(-1, cols):
        for j in range(-1, rows):
            if (i + j) % 2 == 0:
                continue
            q = np.array([[i, j], [i + 1, j], [i + 1, j + 1], [i, j + 1]], float) * sq
            p, ok, _ = project(cid, board_to_world(np.c_[q, np.zeros(4)]))
            cv2.fillPoly(img, [np.round(p * 8).astype(np.int32)], (black,) * 3, cv2.LINE_AA, shift=3)
    return img


def splat_red(img, uv, strength=230):
    """Draw a thin laser line with a soft, realistic profile."""
    acc = np.zeros((H, W), np.float32)
    for u, v in uv:
        x, y = int(round(u)), int(round(v))
        if 1 <= x < W - 1 and 1 <= y < H - 1:
            acc[y, x] = 1.0
    acc = cv2.GaussianBlur(acc, (0, 0), 1.1)
    acc = np.clip(acc / (acc.max() + 1e-9) * 1.6, 0, 1)
    out = img.astype(np.float32)
    out[:, :, 2] = np.maximum(out[:, :, 2], acc * strength)
    out[:, :, 1] = np.maximum(out[:, :, 1], acc * 40)
    return out.clip(0, 255).astype(np.uint8)


def board_pose(R_bw, t_bw):
    return lambda p: p @ R_bw.T + t_bw


def save(img, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return path


# ---------- 1. intrinsics (random board poses in front of each camera) ----------
def intrinsics(cid):
    cols, rows, sq, _ = board_params(cfg, cid)
    R, C = CAMS[cid]
    paths = []
    for k in range(14):
        tries = 0
        while tries < 50:
            tries += 1
            span = (cols + 1) * sq
            centre_cam = np.array([RNG.uniform(-0.15, 0.15) * span, RNG.uniform(-0.1, 0.1) * span, RNG.uniform(1.5, 2.1) * span])
            ang = RNG.uniform(-35, 35, 3)
            Rb, _ = cv2.Rodrigues(np.radians(ang))
            # board frame in camera coords, then to world
            Rb_cam = Rb @ np.diag([1.0, -1.0, -1.0])
            off = np.array([cols * sq / 2, rows * sq / 2, 0])
            to_world = lambda p, Rb_cam=Rb_cam, centre_cam=centre_cam: ((p - off) @ Rb_cam.T + centre_cam) @ R + C
            img = render_board(cid, to_world, cols, rows, sq)
            cuv, cok, _ = project(cid, to_world(np.c_[np.mgrid[0:cols, 0:rows].T.reshape(-1, 2) * sq, np.zeros(cols * rows)]))
            if cok.all() and (cuv[:, 0] > 20).all() and (cuv[:, 0] < W - 20).all() and (cuv[:, 1] > 20).all() and (cuv[:, 1] < H - 20).all():
                paths.append(save(img, OUT / f"intr{cid}_{k:02d}.jpg"))
                break
    calibrate_intrinsics(cfg, cid, paths)
    got = load_calib(cfg, cid)
    Kg = np.array(got["K"])
    print(f"cam{cid} intrinsics: fx={Kg[0,0]:.1f} (true 900) cx={Kg[0,2]:.1f} (512) cy={Kg[1,2]:.1f} (384) err={got['errors']}")


# ---------- 2. turntable ----------
def turntable(cid):
    cols, rows, sq, thick = board_params(cfg, cid)
    step = cfg["calibration"]["turntable_step_deg"]
    pairs = []
    for k, ang in enumerate(np.arange(0, 360, step)):
        Rt = rz(ang)
        if cid == 1:   # flat, face up, offset from centre
            f = lambda p, Rt=Rt: (p + np.array([-70, -40, thick])) @ Rt.T
        elif cid == 3:  # flat, face DOWN on plate top (z=0), small board near centre
            Rflip = np.diag([1.0, -1.0, -1.0])
            f = lambda p, Rt=Rt: ((p @ Rflip.T) + np.array([-38, 26, 0.0])) @ Rt.T
        else:          # standing, facing camera 2 at plate angle 0, lowest corner row 35 mm up
            a = np.radians(120.0)
            xdir = np.array([-np.sin(a), np.cos(a), 0.0])
            ydir = np.array([0, 0, -1.0])
            first_row_h = cfg["hardware"]["cameras"][1]["standing_board_first_row_height_mm"]
            origin = -xdir * cols * sq / 2 + np.array([0, 0, first_row_h + (rows - 1) * sq]) + 30 * np.array([np.cos(a), np.sin(a), 0])
            Rb = np.c_[xdir, ydir, -np.cross(xdir, ydir)]
            f = lambda p, Rt=Rt, Rb=Rb, origin=origin: (p @ Rb.T + origin) @ Rt.T
        img = render_board(cid, f, cols, rows, sq)
        pairs.append((save(img, OUT / f"tt{cid}_{k:02d}.jpg"), float(ang)))
    calibrate_turntable(cfg, cid, pairs)
    c = load_calib(cfg, cid)
    R_t, t_t = np.array(c["R_table"]), np.array(c["t_table"])
    R, C = CAMS[cid]
    # true: X_table = R_true_t @ X_cam + t ; X_cam = R (X_w - C)  ->  X_w = R.T X_cam + C
    z_true_cam = R @ np.array([0, 0, 1.0])
    origin_true_cam = R @ (np.zeros(3) - C)
    z_err = np.degrees(np.arccos(np.clip(np.dot(R_t[2], z_true_cam), -1, 1)))
    origin_est_cam = -R_t.T @ t_t
    print(f"cam{cid} turntable: axis error {z_err:.3f} deg, origin error {np.linalg.norm(origin_est_cam - origin_true_cam):.2f} mm, "
          f"rotation_sign {c['rotation_sign']:+d}, errors {c['errors']}")


# ---------- 3. laser plane ----------
def laser_cal(cid):
    cols, rows, sq, thick = board_params(cfg, cid)
    n, d = laser_plane(cid)
    pairs = []
    poses = []
    if cid == 1:
        for h in (0, 25, 50):
            poses.append(lambda p, h=h: p + np.array([-cols * sq / 2, -rows * sq / 2, thick + h]))
    elif cid == 3:
        Rflip = np.diag([1.0, -1.0, -1.0])
        for h in (0, 25, 40):
            poses.append(lambda p, h=h: (p @ Rflip.T) + np.array([-cols * sq / 2, rows * sq / 2, h]))
    else:
        a = np.radians(120.0)
        xdir = np.array([-np.sin(a), np.cos(a), 0.0])
        ydir = np.array([0, 0, -1.0])
        Rb = np.c_[xdir, ydir, -np.cross(xdir, ydir)]
        for depth in (-25, 0, 25):
            origin = -xdir * cols * sq / 2 + np.array([0, 0, 35 + (rows - 1) * sq]) + depth * np.array([np.cos(a), np.sin(a), 0])
            poses.append(lambda p, origin=origin: p @ Rb.T + origin)
    for k, f in enumerate(poses):
        board = render_board(cid, f, cols, rows, sq, lit=True)
        dark = render_board(cid, f, cols, rows, sq, lit=False)
        # laser line = board plane ∩ laser plane, sampled over the board area
        g = np.stack(np.meshgrid(np.linspace(-sq, cols * sq, 900), np.linspace(-sq, rows * sq, 900)), -1).reshape(-1, 2)
        wp = f(np.c_[g, np.zeros(len(g))])
        on_line = np.abs(wp @ n + d) < 0.6
        uv, ok, _ = project(cid, wp[on_line])
        laser = splat_red(dark, uv[ok])
        lp = save(laser, OUT / f"lz{cid}_{k}_laser.jpg")
        bp = save(board, OUT / f"lz{cid}_{k}_board.jpg")
        pairs.append((lp, bp))   # same as the wizard: (laser photo, lit board photo)
    calibrate_laser(cfg, cid, pairs)
    c = load_calib(cfg, cid)
    R, C = CAMS[cid]
    n_cam_true = R @ n
    n_est = np.array(c["laser_plane"]["normal_cam"])
    ang = np.degrees(np.arccos(abs(np.dot(n_est, n_cam_true))))
    p_est = np.array(c["laser_plane"]["point_cam_mm"])
    p_w = R.T @ p_est + C
    print(f"cam{cid} laser plane: normal error {ang:.3f} deg, point-to-true-plane {abs(p_w @ n + d):.2f} mm, rms {c['errors'].get('laser_rms_mm')}")


# ---------- 4. scan of an asymmetric box ----------
BOX_MIN = np.array([-25.0, -15.0, 0.0])
BOX_MAX = np.array([35.0, 25.0, 50.0])   # 60 x 40 x 50 mm, off-centre


def ray_box(o, dirs):
    inv = 1.0 / np.where(np.abs(dirs) < 1e-12, 1e-12, dirs)
    t1 = (BOX_MIN - o) * inv
    t2 = (BOX_MAX - o) * inv
    tmin = np.max(np.minimum(t1, t2), axis=1)
    tmax = np.min(np.maximum(t1, t2), axis=1)
    hit = (tmax >= np.maximum(tmin, 0))
    return np.where(hit, tmin, np.inf)


LASER_POS = {}
for cid, (R, C) in CAMS.items():
    a = np.radians(LASER_AZ[cid])
    LASER_POS[cid] = np.array([260 * np.cos(a), 260 * np.sin(a), C[2]])


def scan(step):
    sign_true = 1  # plate turns +angle (CCW seen from above)
    for cid in CAMS:
        n, d = laser_plane(cid)
        L = LASER_POS[cid]
        R, C = CAMS[cid]
        # fan of rays inside the laser plane from L
        u_in = np.cross(n, [0, 0, 1.0]); u_in /= np.linalg.norm(u_in)
        to_axis = -L.copy(); to_axis[2] = 0; to_axis /= np.linalg.norm(to_axis)
        angs = np.radians(np.linspace(-60, 60, 3000))
        base_dir = (np.array([0, 0, 30.0]) - L); base_dir /= np.linalg.norm(base_dir)
        perp = np.cross(n, base_dir); perp /= np.linalg.norm(perp)
        dirs = np.outer(np.cos(angs), base_dir) + np.outer(np.sin(angs), perp)
        for k, ang in enumerate(np.arange(0, 360, step)):
            Rt = rz(sign_true * ang)
            # object rotated by ang  <=>  rotate lasers/camera by -ang in object frame
            Ro = Rt.T
            Lo, dirs_o, Co = L @ Ro.T, dirs @ Ro.T, C @ Ro.T
            t = ray_box(np.repeat(Lo[None], len(dirs_o), 0), dirs_o)
            hits_o = Lo + dirs_o * t[:, None]
            hits_o = hits_o[np.isfinite(t)]
            # visible from the camera?
            if len(hits_o):
                v = hits_o - Co
                dist = np.linalg.norm(v, axis=1)
                tc = ray_box(np.repeat(Co[None], len(v), 0), v / dist[:, None])
                vis = np.abs(tc - dist) < 0.3
                hits_w = hits_o[vis] @ Rt.T
                uv, ok, _ = project(cid, hits_w)
                uv = uv[ok]
            else:
                uv = np.zeros((0, 2))
            img = np.full((H, W, 3), 6, np.uint8)
            img = splat_red(img, uv)
            save(img, SCANS / "virt" / f"cam{cid}" / f"laser_{k:03d}_{ang:07.2f}.jpg")
    out = run_laser_scan(cfg, "virt")
    import open3d as o3d
    pts = np.asarray(o3d.io.read_point_cloud(str(out)).points)
    z = pts[:, 2]
    rect = cv2.minAreaRect(pts[:, :2].astype(np.float32))
    print(f"scan: {len(pts)} points, height {z.max()-z.min():.2f} mm (true 50.00), "
          f"footprint {max(rect[1]):.2f} x {min(rect[1]):.2f} mm (true 60.00 x 40.00)")
    # distance of every point to the true box surface, after best yaw/xy fit to the truth
    best = None
    for yaw in np.arange(0, 360, 0.5):
        P = pts @ rz(yaw).T
        c = (P[:, :2].min(0) + P[:, :2].max(0)) / 2
        P2 = P.copy(); P2[:, :2] -= c - (BOX_MIN[:2] + BOX_MAX[:2]) / 2
        q = np.clip(P2, BOX_MIN, BOX_MAX)
        inside = np.all((P2 > BOX_MIN) & (P2 < BOX_MAX), axis=1)
        dd = np.linalg.norm(P2 - q, axis=1)
        dd[inside] = np.min(np.c_[P2[inside] - BOX_MIN, BOX_MAX - P2[inside]], axis=1)
        m = float(np.mean(dd))
        if best is None or m < best[0]:
            best = (m, float(np.percentile(dd, 95)))
    print(f"scan surface error: mean {best[0]:.2f} mm, 95% {best[1]:.2f} mm")
    for cid in CAMS:
        c = load_calib(cfg, cid)
        print(f"  cam{cid} yaw offset saved: {c.get('yaw_offset_deg', 0.0):+.2f} deg")


import os
ONLY = [int(x) for x in os.environ.get('CAMS','1,2,3').split(',')]
for cid in ONLY:
    intrinsics(cid)
for cid in ONLY:
    turntable(cid)
for cid in ONLY:
    laser_cal(cid)
if len(ONLY) == 3:
    scan(4.0)
