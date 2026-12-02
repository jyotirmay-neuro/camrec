"""Phase 1 / Settings schema, profiles and recording duration (plan §7.7, §8.2)."""
import json

import pytest

from helpers import metadata_rows, recordings_in, summary, write_profile

pytestmark = pytest.mark.phase1


def profile(tmp_path, duration='"00:00:03"', extra_cam="", session_extra=""):
    return write_profile(tmp_path / "p.toml", f"""
schema_version = 1
[session]
vendor = "basler"
codec = "FFV1"
encoder = "cpu"
{session_extra}
[[camera]]
serial = "FAKE0001"
subject_id = "m1"
duration = {duration}
{extra_cam}
""")


# ---------------------------------------------------------------- settings schema

def test_settings_list_is_generated_from_schema(cli, make_rig):
    data = json.loads(cli("settings", "--list", "--json", env=make_rig(1).env, check=True).stdout)
    by_name = {s["name"]: s for s in data}
    for s in data:
        assert {"name", "type", "unit", "default", "min", "max", "scope", "advanced", "help"} <= s.keys()
        assert s["help"], f"{s['name']} has no help text"
    # v5.4 tunables are reachable without editing code
    for name in ("h265_crf", "h264_crf", "gop_frames", "chunk_minutes", "fsync_interval_s",
                 "min_frame_psnr_db", "max_mean_bias", "pylon_buffer_bytes", "no_frame_stall_s"):
        assert name in by_name, name
    dur = by_name["duration"]
    assert dur["default"] == "05:00:00"
    assert dur["max"] == "24:00:00"


# ---------------------------------------------------------------- duration validation

@pytest.mark.parametrize("bad", ['"24:00:01"', '"25:00:00"', '"00:00:00"', '"-00:00:01"', '"1h"'])
def test_invalid_durations_refused_before_opening_cameras(cli, make_rig, tmp_path, bad):
    rig = make_rig(1)
    proc = cli("record", "--profile", profile(tmp_path, bad), "--output", tmp_path / "out", env=rig.env)
    assert proc.returncode == 2
    assert "duration" in (proc.stderr + proc.stdout).lower()
    assert not recordings_in(tmp_path / "out")


@pytest.mark.parametrize("ok", ['"00:00:01"', '"24:00:00"', '"free"'])
def test_valid_durations_accepted_by_validator(camrec, tmp_path, ok):
    prof = __import__("camrec.settings.profiles", fromlist=["x"])
    p = prof.load_profile(profile(tmp_path, ok))
    cam = p.cameras[0]
    if ok == '"free"':
        assert cam.duration is None
    else:
        assert 1 <= cam.duration.total_seconds() <= 24 * 3600


def test_default_duration_is_five_hours(camrec, tmp_path):
    prof = __import__("camrec.settings.profiles", fromlist=["x"])
    p = prof.load_profile(write_profile(tmp_path / "d.toml", """
schema_version = 1
[session]
vendor = "basler"
[[camera]]
serial = "FAKE0001"
subject_id = "m1"
"""))
    assert p.cameras[0].duration.total_seconds() == 5 * 3600


def test_duration_too_long_via_controller(controller, make_rig, errors):
    rig = make_rig(1)
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    with pytest.raises(errors.DurationTooLong):
        cam.configure(duration="24:00:01")


# ---------------------------------------------------------------- duration behaviour

@pytest.mark.parametrize("seconds", [10, 3600])
def test_fixed_duration_stops_on_exact_frame(controller, make_rig, seconds):
    rig = make_rig(1)
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    hh, rem = divmod(seconds, 3600)
    cam.configure(duration=f"{hh:02d}:{rem // 60:02d}:{rem % 60:02d}", codec="FFV1")
    cam.start()
    res = cam.wait_finished(timeout=1800)
    s = res.summary
    assert res.stop_reason == "duration_reached" == s["stop_reason"]
    assert s["duration"] == {"mode": "fixed", "seconds": seconds}
    rows = metadata_rows(res.path)
    t = [int(r["frame_time_ns"]) for r in rows]
    elapsed_ns = seconds * 1_000_000_000
    period_ns = 1e9 / 30.0
    # last frame is the first whose camera time reaches start + duration; nothing after it
    assert t[-1] - t[0] >= elapsed_ns - period_ns
    assert t[-2] - t[0] < elapsed_ns
    assert s["joined"]["verified"] is True


@pytest.mark.slow
def test_fixed_24h_duration_on_virtual_clock(controller, testing, make_rig):
    cams = [testing.FakeCameraSpec(serial="FAKE0001", vendor="basler", model="a2A2048-114umBAS",
                                   width=8, height=8, fps=1.0, pixel_format="Mono8", tick_hz=1e9)]
    rig = make_rig(cameras=cams)
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration="24:00:00", codec="FFV1")
    cam.start()
    res = cam.wait_finished(timeout=6 * 3600)
    assert res.stop_reason == "duration_reached"
    assert res.summary["frames"]["recorded"] == 24 * 3600 + 1 or res.summary["frames"]["recorded"] == 24 * 3600
    assert res.summary["joined"]["verified"] is True


def test_free_run_stops_on_user_stop(controller, make_rig):
    rig = make_rig(1, clock="real")
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration=None, codec="FFV1")
    cam.start()
    import time
    time.sleep(3)
    cam.stop()
    res = cam.wait_finished(timeout=120)
    assert res.stop_reason == "user"
    assert res.summary["duration"]["mode"] == "free"
    assert res.summary["frames"]["missing"] == 0
    assert res.summary["joined"]["verified"] is True


def test_free_run_stops_cleanly_at_disk_reserve(controller, make_rig):
    rig = make_rig(1)
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration=None, codec="FFV1")
    cam.start()
    rig.set_disk_free(1)                       # below any reserve
    res = cam.wait_finished(timeout=300)
    s = res.summary
    assert res.stop_reason == "disk_reserve"
    assert s["frames"]["lost_by_cause"].get("disk_full", 0) == 0, "reserve stop is not a loss"
    assert s["joined"]["verified"] is True


def test_free_run_never_refused_by_duration_rule(capacity, tmp_path):
    m = capacity.MachineProfile(cores=8, ram_available_bytes=8 << 30, disk_write_bytes_s=400e6,
                                disk_free_bytes=10 << 30, usb_controllers={"c0": ["FAKE0001"]},
                                encoder_fps={"FFV1": 500.0}, verify_fps={"FFV1": 800.0})
    cams = [dict(serial="FAKE0001", width=2064, height=1552, fps=30.0, bytes_per_pixel=1)]
    free = capacity.plan(cams, tmp_path, duration=None, codec="FFV1", machine=m)
    assert not free.refused
    assert any(v.resource == "disk" and v.level in {"warn", "red"} and "until" in v.message.lower()
               for v in free.verdicts), "free run must show time until disk reserve"
    fixed = capacity.plan(cams, tmp_path, duration=24 * 3600, codec="FFV1", machine=m)
    assert fixed.refused, "fixed 24 h FFV1 full-res cannot fit 10 GiB: rule (c)"


def test_v54_settings_import(camrec, tmp_path, monkeypatch):
    paths = __import__("camrec.paths", fromlist=["x"])
    imp = __import__("camrec.settings.legacy", fromlist=["x"])
    old = tmp_path / "recorder_settings.json"
    old.write_text(json.dumps({"max_duration": "00:00:00", "exposure_us": 8000, "output_dir": str(tmp_path)}))
    monkeypatch.setenv("CAMREC_CONFIG_DIR", str(tmp_path / "cfg"))
    result = imp.import_v54_settings(old)
    assert old.exists(), "the v5.4 file is copied, never moved"
    assert result.duration is None, "v5.4 00:00:00 meant no limit -> free run"
    assert paths.settings_file().exists()
    assert json.loads(paths.settings_file().read_text())["migrated_from"] == str(old)


def test_headless_record_profile_end_to_end(cli, make_rig, tmp_path):
    rig = make_rig(1)
    proc = cli("record", "--profile", profile(tmp_path), "--output", tmp_path / "out", "--json",
               env=rig.env, timeout=600)
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
    assert len(lines) == 1 and lines[0]["stop_reason"] == "duration_reached"
    recs = recordings_in(tmp_path / "out")
    assert len(recs) == 1 and summary(recs[0])["joined"]["verified"] is True
