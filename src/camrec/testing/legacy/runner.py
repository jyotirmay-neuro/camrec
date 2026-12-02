"""Run the v5.4 recorder headless against fakepylon (golden equivalence and v5.4 crash fixtures).

`run_v54()` starts a child process (`python -m camrec.testing.legacy.child ...`) so v5.4's module-level
state, threads and logging never leak into the caller. The child:

1. installs fakepylon with the rig's cameras and faults, then imports v5.4;
2. builds v5.4's CameraWorker and ChunkEncoder exactly as v5.4's App does, without a Tk window;
3. starts grabbing with the camera's gate closed, starts recording, then releases exactly N frames, so the
   recording holds frames 0..N-1 (minus any dropped by the fault plan);
4. stops, waits for the RAW writer, the per-chunk encode + verify and the join, and prints the recording
   folder as JSON. With `crash_after_frames` it exits abruptly instead, leaving RAW behind.

ffmpeg runs with one thread (`ChunkEncoder.threads = 1`) so encoded output is reproducible.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from camrec.testing.specs import RigSpec

CRASH_EXIT_CODE = 70
POOL_BYTES = 64 * 1024 * 1024


def run_v54(rig, seconds: float, output_dir: Path, codec: str = "FFV1", serial: str | None = None,
            timeout: float = 600.0) -> Path:
    """Record `seconds` worth of frames with v5.4; return the recording folder.

    `rig` is a RigSpec or anything with `to_dict()` giving {"cameras": [...], "faults": {...}} (e.g. FakeRig).
    """
    spec = rig if isinstance(rig, RigSpec) else RigSpec.from_dict(rig.to_dict())
    cam = next(c for c in spec.cameras if serial is None or c.serial == serial)
    frames = max(1, round(seconds * cam.fps))
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        rig_file = Path(tmp) / "rig.json"
        rig_file.write_text(json.dumps(spec.to_dict()), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-m", "camrec.testing.legacy.child", "--rig", str(rig_file), "--serial", cam.serial,
             "--out", str(output_dir), "--frames", str(frames), "--codec", codec],
            capture_output=True, text=True, timeout=timeout)
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
    crashed = proc.returncode == CRASH_EXIT_CODE
    if (proc.returncode != 0 and not crashed) or not lines:
        raise RuntimeError(f"v5.4 run failed (exit {proc.returncode}):\n{proc.stdout[-3000:]}\n{proc.stderr[-6000:]}")
    return Path(lines[-1]["root"])


# ---------------------------------------------------------------------------- child process

def _wait(predicate, timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise TimeoutError(f"timed out waiting for {what}")
        time.sleep(0.02)


def _child(args: argparse.Namespace) -> int:
    from camrec.testing import fakepylon

    spec = RigSpec.from_dict(json.loads(Path(args.rig).read_text(encoding="utf-8")))
    cam_spec = next(c for c in spec.cameras if c.serial == args.serial)
    fault = spec.fault(args.serial)
    # Missing nodes raise (pre-26.6 pypylon behaviour). With 26.6+ placeholders v5.4 refuses to start on a
    # camera without BalanceWhiteAuto (see tests/unit/testing/test_legacy_runner.py); v5.4 is known to work
    # in the lab with pypylon 26.8, so the field behaviour is the raising one until the bench says otherwise.
    pylon = fakepylon.install(spec.cameras, spec.faults, clock="virtual", placeholder_nodes=args.placeholders)
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)

    from camrec.testing.legacy import v54  # after fakepylon is installed

    tools = v54.detect_ffmpeg_tools()
    worker = v54.CameraWorker()
    encoder = v54.ChunkEncoder(tools, pause_fn=worker.encoder_should_pause, post_event=worker._post,
                               mixed_policy="keep")
    encoder.threads = 1
    worker.encoder = encoder
    worker.serial = cam_spec.serial
    worker.settings.update(fps=float(cam_spec.fps), binning=(1, 1))
    worker.connect()
    device = pylon.fake_camera(cam_spec.serial)

    with worker.cam_lock:
        worker.want_acquisition = True
        worker._start_grabbing_locked(reset_stats=True)
    root = worker.start_recording(Path(args.out), name="v54", max_duration_s=0,
                                  chunk_minutes=v54.MIN_CHUNK_MINUTES, pool_bytes=POOL_BYTES,
                                  codec=args.codec, encoder_choice="cpu")
    print(json.dumps({"root": str(root)}), flush=True)
    device.gate.open(args.frames)

    def acquired() -> int:
        return worker.snapshot_stats().acquired

    if fault.crash_after_frames is not None:
        _wait(lambda: acquired() >= fault.crash_after_frames, 120, "frames before the crash")
        session = worker.session
        _wait(lambda: session.snapshot().recorded >= fault.crash_after_frames, 60, "RAW frames on disk")
        sys.stdout.flush()
        os._exit(CRASH_EXIT_CODE)     # no cleanup at all: what v5.4 finds after a crash

    _wait(lambda: acquired() >= args.frames, 300, f"{args.frames} frames")
    session = worker.session
    worker.stop_recording("user")
    _wait(session.finished.is_set, 300, "the RAW writer")
    worker.stop_acquisition()
    joined = v54.joined_path(root, args.codec)

    def done() -> bool:
        st = encoder.snapshot()
        if st.video_errors or st.join_errors:
            raise RuntimeError(f"v5.4 encoder failed: {st.video_errors} chunk error(s), {st.join_errors} join "
                               f"error(s); see {root / 'recording.log'}")
        return joined.exists() and encoder.pending() == 0

    _wait(done, 600, "encode, verify and join")
    worker.close()
    encoder.shutdown(kill=False)
    print(json.dumps({"root": str(root), "joined": str(joined)}), flush=True)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rig", required=True)
    p.add_argument("--serial", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--frames", type=int, required=True)
    p.add_argument("--codec", default="FFV1")
    p.add_argument("--placeholders", action="store_true", help="model pypylon >= 26.6 placeholder nodes")
    return _child(p.parse_args(argv))
