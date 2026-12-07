"""Unit tests for the capacity planner (Phase 1 Task 11, plan §7.3)."""

from __future__ import annotations

import json

import pytest

from camrec import capacity
from camrec.controller import Controller
from camrec.errors import RefusedByPreflight
from camrec.testing import FakeCameraSpec, FakeRig


def machine(**kw):
    base = dict(cores=8, ram_available_bytes=16 << 30, disk_write_bytes_s=400e6, disk_free_bytes=2 << 40,
                usb_controllers={"c0": ["S1", "S2"]}, encoder_fps={"FFV1": 300.0, "H264": 200.0},
                verify_fps={"FFV1": 500.0, "H264": 600.0}, gpu_sessions=2)
    base.update(kw)
    return capacity.MachineProfile(**base)


def cam(serial="S1", w=1032, h=776, fps=30.0, **kw):
    return dict(serial=serial, width=w, height=h, fps=fps, bytes_per_pixel=1, **kw)


def verdict(plan, resource):
    return plan.verdict(resource)


def test_comfortable_pc_is_all_ok(tmp_path):
    p = capacity.plan([cam()], tmp_path, duration=600, codec="FFV1", machine=machine())
    assert p.worst == "ok" and not p.refused, [v.message for v in p.verdicts]
    assert len({v.resource for v in p.verdicts}) == len(p.verdicts), "one verdict per resource"


def test_free_run_hours_until_reserve_levels(tmp_path):
    small = capacity.plan([cam(w=64, h=48)], tmp_path, codec="FFV1", machine=machine())
    assert verdict(small, "disk").level == "ok" and "until the disk reserve" in verdict(small, "disk").message
    tight = capacity.plan([cam()], tmp_path, codec="FFV1", machine=machine(disk_free_bytes=200 << 30))
    assert verdict(tight, "disk").level == "warn" and not tight.refused


def test_fixed_duration_that_fits_is_not_refused(tmp_path):
    p = capacity.plan([cam()], tmp_path, duration=3600, codec="FFV1", machine=machine(disk_free_bytes=200 << 30))
    assert not p.refused and "needs" in verdict(p, "disk").message


def test_slow_disk_is_red_not_refused(tmp_path):
    p = capacity.plan([cam(w=2064, h=1552)], tmp_path, duration=60, codec="FFV1",
                      machine=machine(disk_write_bytes_s=50e6))
    assert verdict(p, "disk").level == "red" and not p.refused


def test_unmeasured_speeds_warn(tmp_path):
    p = capacity.plan([cam()], tmp_path, duration=60, codec="H265", machine=machine(encoder_fps={}, verify_fps={},
                                                                                     usb_controllers={}))
    assert verdict(p, "encoder").level == "warn" and "bench" in verdict(p, "encoder").message
    assert verdict(p, "verify").level == "warn"
    assert verdict(p, "usb").level == "ok" and "unknown" in verdict(p, "usb").message


def test_verification_shares_the_cpu(tmp_path):
    p = capacity.plan([cam(), cam("S2")], tmp_path, duration=60, codec="FFV1",
                      machine=machine(encoder_fps={"FFV1": 100.0}, verify_fps={"FFV1": 100.0}))
    assert verdict(p, "encoder").level in {"ok", "warn"}
    assert verdict(p, "verify").level == "red" and "backlog grows" in verdict(p, "verify").message


def test_unknown_gpu_session_limit_warns(tmp_path):
    p = capacity.plan([cam(codec="h264_nvenc")], tmp_path, duration=60, codec="FFV1",
                      machine=machine(gpu_sessions=None, encoder_fps={"h264_nvenc": 900.0}))
    assert verdict(p, "gpu_sessions").level == "warn" and "cpu" in verdict(p, "gpu_sessions").message.lower()


def test_fps_pixels_scales_the_speed_table(tmp_path):
    m = machine(encoder_fps={"FFV1": 30.0}, fps_pixels=1032 * 776)
    big = capacity.plan([cam(w=2064, h=1552)], tmp_path, duration=60, codec="FFV1", machine=m)
    small = capacity.plan([cam(w=516, h=388)], tmp_path, duration=60, codec="FFV1", machine=m)
    assert verdict(big, "encoder").level == "red" and verdict(small, "encoder").level == "ok"


def test_ram_share_below_minimum_is_red_but_one_camera_fits(tmp_path):
    fb = 2064 * 1552
    m = machine(ram_available_bytes=(512 << 20) + 40 * fb)
    p = capacity.plan([cam("S1", 2064, 1552), cam("S2", 2064, 1552)], tmp_path, duration=60, codec="FFV1", machine=m)
    assert verdict(p, "ram").level == "red" and not verdict(p, "ram").refuse


def test_rig_machine_replaces_the_measurement(tmp_path):
    rig = FakeRig(cameras=[], machine=machine(cores=3), workdir=tmp_path / "rig")
    assert capacity.measure_machine(tmp_path, rig.env).cores == 3


def test_measure_machine_without_a_rig(tmp_path):
    m = capacity.measure_machine(tmp_path, env={})
    assert m.cores >= 1 and m.disk_free_bytes > 0 and m.ram_available_bytes > 0
    assert m.disk_write_bytes_s is None or m.disk_write_bytes_s > 0
    assert not list(tmp_path.glob(".camrec_disk_test_*")), "the speed test file is removed"


# ---------------------------------------------------------------------------- controller

def a2a(serial="FAKE0001", **kw):
    base = dict(vendor="basler", model="a2A2048-114umBAS", width=64, height=48, fps=30.0, pixel_format="Mono8",
                tick_hz=1e9)
    base.update(kw)
    return FakeCameraSpec(serial=serial, **base)


def test_start_refuses_a_fixed_duration_that_cannot_fit(tmp_path):
    rig = FakeRig(cameras=[a2a(width=2064, height=1552)], workdir=tmp_path / "rig",
                  machine=machine(disk_free_bytes=20 << 30))
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        cam = ctl.open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
        cam.configure(duration="24:00:00", codec="FFV1")
        with pytest.raises(RefusedByPreflight, match=r"\(c\)") as exc:
            cam.start()
        assert exc.value.verdicts
        assert not (tmp_path / "out").exists() or not list((tmp_path / "out").rglob("session.json")), \
            "refused before any recording folder is made"
    finally:
        ctl.close()


def test_preflight_and_hard_refusal_cannot_be_accepted(tmp_path):
    rig = FakeRig(cameras=[a2a(width=2064, height=1552)], workdir=tmp_path / "rig",
                  machine=machine(disk_free_bytes=20 << 30, usb_controllers={"c0": ["FAKE0001"]}))
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        sess = ctl.open_session(vendor="basler")
        cam = sess.add_camera("FAKE0001", subject_id="m1")
        cam.configure(duration="24:00:00", codec="FFV1", binning=1)
        plan = sess.preflight()
        assert plan.cameras[0]["width"] == 2064 and plan.cameras[0]["duration"] == 24 * 3600
        assert plan.refused
        with pytest.raises(RefusedByPreflight):
            sess.accept_warnings(plan)
        cam.configure(duration=None)
        plan = sess.preflight()
        assert not plan.refused and "until the disk reserve" in plan.verdict("disk").message
        sess.accept_warnings(plan)
        assert sess.capacity["overridden"] is True
        json.dumps(sess.capacity)                       # serialisable for session_group.json
    finally:
        ctl.close()
