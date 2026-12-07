"""Unit tests for the Controller package (Phase 1 Task 6): locks, decisions, durations, discovery, summaries,
and one short end-to-end recording on the fake rig."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest

from camrec.controller import Controller
from camrec.controller.camera_session import parse_duration
from camrec.controller.decisions import DecisionQueue
from camrec.controller.recovery import clear_stale_marker, discover, is_live
from camrec.controller.results import LOSS_CAUSES, finalize_summary
from camrec.core.config import ACTIVE_MARKER, STAGING_DIRNAME
from camrec.errors import CameraInUse, DurationTooLong, ProfileError, SubjectRequired, VendorMismatch
from camrec.platform import acquire_instance_lock, is_locked
from camrec.testing import FakeCameraSpec, FakeRig


def a2a(serial="FAKE0001", **kw):
    base = dict(vendor="basler", model="a2A2048-114umBAS", width=32, height=24, fps=30.0, pixel_format="Mono8",
                tick_hz=1e9)
    base.update(kw)
    return FakeCameraSpec(serial=serial, **base)


@pytest.fixture
def rig(tmp_path):
    return FakeRig(cameras=[a2a(), a2a("FLIR0001", vendor="flir", model="BFS-U3-16S2M")], workdir=tmp_path / "rig")


@pytest.fixture
def ctl(rig, tmp_path):
    c = Controller(output_dir=tmp_path / "out", env=rig.env)
    yield c
    c.close()


# ---------------------------------------------------------------- locks

def test_lock_is_exclusive_and_released(tmp_path):
    p = tmp_path / "x.lock"
    a = acquire_instance_lock(p)
    assert a is not None and is_locked(p)
    assert acquire_instance_lock(p) is None, "a second handle in the same process must not get it"
    a.write_text("pid=1\n")
    a.release()
    assert not is_locked(p)
    b = acquire_instance_lock(p)
    assert b is not None
    b.release()


def test_lock_held_by_another_process_and_dropped_when_it_dies(tmp_path):
    p = tmp_path / "y.lock"
    code = ("import sys, time; from camrec.platform import acquire_instance_lock; "
            f"l = acquire_instance_lock(r'{p}'); print('locked' if l else 'busy', flush=True); time.sleep(60)")
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "locked"
        assert is_locked(p)
    finally:
        child.kill()
        child.wait(30)
    # Windows releases a dead process's byte-range locks asynchronously, shortly after it exits
    deadline = time.monotonic() + 10
    while is_locked(p) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not is_locked(p), "the OS drops the lock with its process"


def test_missing_lock_file_is_not_locked(tmp_path):
    assert not is_locked(tmp_path / "nope.lock")


# ---------------------------------------------------------------- decisions

def test_one_decision_per_kind_and_answer():
    posted = []
    q = DecisionQueue(on_post=posted.append)
    d1 = q.post("mixed_encoders", "GPU failed", ("cpu", "gpu", "keep"), "cpu")
    d2 = q.post("mixed_encoders", "GPU failed again", ("cpu", "gpu", "keep"), "cpu")
    assert d1 is d2 and len(q) == 1 and len(posted) == 1
    assert q.pending() == [d1]
    threading.Timer(0.05, d1.answer, args=("keep",)).start()
    assert d1.wait(5) == "keep" and d1.answered_by == "user"
    with pytest.raises(ValueError):
        d1.answer("maybe")


def test_unanswered_decision_takes_default():
    d = DecisionQueue().post("q", "?", ("a", "b"), "b")
    assert d.wait(0.01) == "b" and "default" in d.answered_by


# ---------------------------------------------------------------- durations

@pytest.mark.parametrize("value,expected", [(None, None), ("free", None), ("00:00:05", 5), (5, 5),
                                            (timedelta(hours=24), 86400)])
def test_parse_duration(value, expected):
    got = parse_duration(value)
    assert (got is None) if expected is None else got.total_seconds() == expected


@pytest.mark.parametrize("value", ["24:00:01", 86401, timedelta(hours=25)])
def test_parse_duration_too_long(value):
    with pytest.raises(DurationTooLong):
        parse_duration(value)


@pytest.mark.parametrize("value", ["00:00:00", "1h", 0, [1]])
def test_parse_duration_invalid(value):
    with pytest.raises(ProfileError):
        parse_duration(value)


# ---------------------------------------------------------------- session rules

def test_session_rules(ctl):
    sess = ctl.open_session(vendor="basler")
    with pytest.raises(SubjectRequired):
        sess.add_camera("FAKE0001", subject_id="  ")
    with pytest.raises(VendorMismatch):
        sess.add_camera("FLIR0001", subject_id="m2")
    cam = sess.add_camera("FAKE0001", subject_id="m1")
    with pytest.raises(DurationTooLong):
        cam.configure(duration="24:00:01")
    with pytest.raises(ProfileError):
        cam.configure(codec="AV1")
    with pytest.raises(ProfileError):
        cam.configure(brightness=3)
    listed = {a.serial: a for a in sess.available_cameras()}
    assert not listed["FLIR0001"].selectable and "vendor" in listed["FLIR0001"].reason
    assert not listed["FAKE0001"].selectable, "already in the session"
    assert sess.folder is None, "nothing is created before a camera starts"


# ---------------------------------------------------------------- discovery and recovery helpers

def _rec(root: Path, live=False):
    (root / STAGING_DIRNAME).mkdir(parents=True)
    (root / "session.json").write_text("{}")
    if live:
        return acquire_instance_lock(root / STAGING_DIRNAME / ACTIVE_MARKER)
    (root / STAGING_DIRNAME / ACTIVE_MARKER).write_text("pid=1\n")
    return None


def test_discover_depth_and_live_markers(tmp_path):
    a = tmp_path / "out" / "session_1" / "m1_FAKE0001_x"
    b = tmp_path / "out" / "session_1" / "m2_FAKE0002_x"
    deep = tmp_path / "out" / "a" / "b" / "c" / "rec"
    stale = _rec(a)
    held = _rec(b, live=True)
    _rec(deep)
    try:
        found = discover(tmp_path / "out")
        assert set(found) == {a, b}, "depth <= 3 below the given folder"
        assert discover(a / STAGING_DIRNAME) == [a]
        assert not is_live(a) and is_live(b)
        assert clear_stale_marker(a) and not (a / STAGING_DIRNAME / ACTIVE_MARKER).exists()
        assert not clear_stale_marker(b) and (b / STAGING_DIRNAME / ACTIVE_MARKER).exists()
    finally:
        assert stale is None
        held.release()


def test_finalize_summary_after_a_crash(tmp_path):
    root = tmp_path / "rec"
    root.mkdir()
    (root / "session.json").write_text(json.dumps({
        "app_version": "0.1", "camera": {"vendor": "basler", "model": "m", "serial": "S1", "interface": "usb3"},
        "descriptor": {"id": "basler/m"}, "duration": {"mode": "free", "seconds": None},
        "encoder_binding": {"encoder": "ffv1", "preset": "", "crf": None, "ffmpeg_version": "x"},
        "ram_pool": {"bytes": 10, "lock": "unlocked"}, "recording": {"fps": 30.0}}))
    (root / "rec.mkv").write_bytes(b"x")
    (root / "recording_summary.json").write_text(json.dumps({
        "note": "program ended without a summary", "joined": {"file": "rec.mkv", "frames": 90, "frames_missing": 2,
                                                              "measured_fps": 30.0, "constant_rate": False}}))
    s = finalize_summary(root)
    assert s["stop_reason"] == "error"
    assert s["frames"] == {"recorded": 90, "missing": 2,
                           "lost_by_cause": {**dict.fromkeys(LOSS_CAUSES, 0), "transport": 2}}
    assert s["joined"]["verified"] is True and s["joined"]["path"] == str(root / "rec.mkv")
    assert s["camera"] == {"vendor": "basler", "model": "m", "serial": "S1"}
    assert s["timing"] == {"nominal_fps": 30.0, "measured_fps": 30.0, "cfr_ok": False}
    assert finalize_summary(root) == json.loads((root / "recording_summary.json").read_text()), "idempotent"


def test_finalize_summary_leaves_v54_folders_alone(tmp_path):
    (tmp_path / "session.json").write_text(json.dumps({"application": "Basler IR Recorder v5.4"}))
    assert finalize_summary(tmp_path) is None


# ---------------------------------------------------------------- one short recording

def test_short_recording(ctl):
    cam = ctl.open_session(vendor="basler").add_camera("FAKE0001", subject_id="m 1/x")
    cam.configure(duration="00:00:01", codec="FFV1")
    cam.start()
    res = cam.wait_finished(timeout=120)
    assert cam.recording.preview_frame is not None
    assert cam.recording.preview_frame.flags.owndata, "preview must outlive the returned driver buffer"
    assert res.stop_reason == "duration_reached"
    s = res.summary
    assert s["frames"]["recorded"] == 30 and s["frames"]["missing"] == 0
    assert s["joined"]["verified"] and Path(s["joined"]["path"]).exists()
    assert res.path.name.startswith("m 1_x_FAKE0001_"), "subject sanitised into the folder name"
    group = json.loads((res.path.parent / "session_group.json").read_text())
    assert group["cameras"][0]["folder"] == res.path.name and group["cameras"][0]["stop_reason"] == "duration_reached"
    names = [json.loads(line)["attributes"]["event"] for line in (res.path / "events.jsonl").read_text().splitlines()]
    assert names.index("recording_started") < names.index("recording_stopped") < names.index("joined")
    assert not is_live(res.path) and not (res.path / STAGING_DIRNAME).exists()


def test_camera_in_use_is_refused_until_released(tmp_path):
    rig = FakeRig(cameras=[a2a()], clock="real", workdir=tmp_path / "rig")
    first = Controller(output_dir=tmp_path / "a", env=rig.env)
    second = Controller(output_dir=tmp_path / "b", env=rig.env)
    try:
        cam = first.open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
        cam.configure(duration=None, codec="FFV1")
        cam.start()
        assert is_live(cam.recording.root)
        cam2 = second.open_session(vendor="basler").add_camera("FAKE0001", subject_id="m2")
        cam2.configure(duration=None, codec="FFV1")
        with pytest.raises(CameraInUse, match="in use"):
            cam2.start()
        assert not (tmp_path / "b").exists(), "a refused start creates nothing"
        cam.stop()
        res = cam.wait_finished(timeout=120)
        assert res.stop_reason == "user" and res.summary["joined"]["verified"]
        cam2.start()                                   # free again once the first recording let go
        cam2.stop()
        assert cam2.wait_finished(timeout=120).stop_reason == "user"
    finally:
        first.close()
        second.close()


def test_fixed_duration_host_clock_backup_while_camera_is_lost(tmp_path):
    """Camera unplugged for good mid-run: the host clock ends the fixed duration (plan §7.7 backup)."""
    from camrec.testing import FaultPlan
    rig = FakeRig(cameras=[a2a()], faults={"FAKE0001": FaultPlan(disconnect_after_frames=15)}, clock="real",
                  workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        cam = ctl.open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
        cam.configure(duration="00:00:02", codec="FFV1")
        t0 = time.monotonic()
        cam.start()
        res = cam.wait_finished(timeout=120)
        assert res.stop_reason == "duration_reached"
        assert time.monotonic() - t0 < 30, "stopped by the host clock, not left waiting for the camera"
        assert res.summary["frames"]["recorded"] == 15
        assert res.summary["joined"]["verified"] is True
    finally:
        ctl.close()
