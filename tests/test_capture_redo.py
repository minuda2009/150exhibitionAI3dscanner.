"""
tests/test_capture_redo.py

What it does:
  Proves that a door pause in the laser round does not advance the step. After
  Resume, the same step index and angle are captured again, the same files are
  overwritten, and the step is recorded only once.

How to run:
  python -m pytest tests/test_capture_redo.py
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import scanner.capture as capture
from scanner.capture import ScanControl, run_capture
from scanner.common import DoorOpenError, load_config


class FakeHardware:
    """Minimal controller/camera stand-in that opens the door after one frame."""

    instances: list["FakeHardware"] = []

    def __init__(self, cfg):
        self.cfg = cfg
        self.instances.append(self)
        self.door_open = False
        self.door_triggered = False
        self.capture_counts: dict[int, int] = {1: 0, 2: 0, 3: 0}
        self.goto_targets: list[float] = []
        self.release_calls = 0

    def check_health(self):
        return {"controller": True, "cameras": {"1": True, "2": True, "3": True}}

    def configure_turntable(self, hspr):
        pass

    def unlock_camera(self, cam_id):
        pass

    def lock_camera(self, cam_id):
        pass

    def set_laser(self, laser_id, on):
        if on and self.door_open:
            raise DoorOpenError("error 409 door open")

    def set_lights(self, on):
        pass

    def get_status(self, timeout_s=None):
        return SimpleNamespace(door_open=self.door_open)

    def goto_deg(self, target_deg):
        self.goto_targets.append(float(target_deg))
        return float(target_deg)

    def release_motor(self):
        self.release_calls += 1

    def capture_jpeg(self, cam_id):
        self.capture_counts[cam_id] += 1
        if cam_id == 1 and not self.door_triggered:
            self.door_triggered = True
            self.door_open = True
            return b"first-frame"
        return b"second-frame"


def _temp_cfg(tmp_path: Path) -> dict:
    cfg = load_config()
    cfg["paths"]["calib_dir"] = str(tmp_path / "calib")
    cfg["paths"]["scans_dir"] = str(tmp_path / "scans")
    cfg["paths"]["data_dir"] = str(tmp_path / "data")
    cfg["scan"]["full_step_deg"] = 120.0
    cfg["scan"]["quick_step_deg"] = 120.0
    cfg["scan"]["photo_step_deg"] = 360.0
    cfg["scan"]["capture_dark_default"] = False
    cfg["scan"]["exposure_settle_s"] = 0.0
    cfg["processing"]["live_preview"] = False
    return cfg


def test_resume_redoes_current_angle(tmp_path: Path, monkeypatch) -> None:
    cfg = _temp_cfg(tmp_path)
    monkeypatch.setattr(capture, "HardwareClient", FakeHardware)

    control = ScanControl()
    errors: list[BaseException] = []

    def run() -> None:
        try:
            run_capture(
                cfg=cfg,
                scan_name="redo",
                quick=False,
                capture_dark=False,
                control=control,
            )
        except BaseException as exc:  # surface thread failures in the test
            errors.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()

    deadline = time.time() + 10.0
    while time.time() < deadline and not control.pause_event.is_set():
        time.sleep(0.01)
    assert control.pause_event.is_set(), "capture never paused for the open door"
    assert control.pause_reason == "door"

    # Close the door and let the operator resume.
    fake = FakeHardware.instances[0]
    fake.door_open = False
    control.resume()
    worker.join(timeout=10.0)

    assert not worker.is_alive(), "capture did not finish after Resume"
    assert not errors, f"capture raised: {errors[0]!r}"

    scan_dir = tmp_path / "scans" / "redo"
    meta = json.loads((scan_dir / "scan.json").read_text(encoding="utf-8"))
    laser_steps = [step for step in meta["steps"] if step["round"] == "laser"]
    assert [step["step"] for step in laser_steps] == [0, 1, 2]
    assert [step["angle_deg"] for step in laser_steps] == [0.0, 120.0, 240.0]

    step_zero_file = scan_dir / "cam1" / "laser_000_0000.00.jpg"
    assert step_zero_file.read_bytes() == b"second-frame"
    assert fake.capture_counts[1] == 5  # step 0 twice, steps 1-2, then one photo
    assert fake.goto_targets[:3] == [120.0, 240.0, 360.0]
