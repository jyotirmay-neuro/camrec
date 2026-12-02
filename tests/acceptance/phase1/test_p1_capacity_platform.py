"""Phase 1 / Capacity planner (plan §7.3) and platform services with honest status (plan §9)."""
import json
import sys

import pytest


pytestmark = pytest.mark.phase1

SERVICES = {"keep_awake", "shutdown_hold", "priority", "child_lifetime", "pause_encoder", "lock_ram",
            "available_ram", "preallocate", "durable_write", "filesystem_check", "os_drive_reserve",
            "single_instance", "restart_pending", "power", "gpu_names", "usb_topology", "camera_access"}


def machine(capacity, **kw):
    base = dict(cores=8, ram_available_bytes=16 << 30, disk_write_bytes_s=400e6, disk_free_bytes=2 << 40,
                usb_controllers={"c0": ["S1", "S2", "S3", "S4"]},
                encoder_fps={"H265": 60.0, "H264": 200.0, "FFV1": 300.0, "fakegpu": 900.0},
                verify_fps={"H265": 400.0, "H264": 600.0, "FFV1": 500.0}, gpu_sessions=3)
    base.update(kw)
    return capacity.MachineProfile(**base)


def cams(n, w=1032, h=776, fps=30.0):
    return [dict(serial=f"S{i}", width=w, height=h, fps=fps, bytes_per_pixel=1) for i in range(1, n + 1)]


def by_resource(plan):
    return {v.resource: v for v in plan.verdicts}


def test_every_resource_has_a_verdict(capacity, tmp_path):
    p = capacity.plan(cams(2), tmp_path, duration=3600, codec="H265", machine=machine(capacity))
    assert {"usb", "disk", "encoder", "verify", "gpu_sessions", "ram", "cpu"} <= by_resource(p).keys()
    for v in p.verdicts:
        assert v.level in {"ok", "warn", "red"} and v.message


def test_insufficient_pc_warns_but_does_not_refuse(capacity, tmp_path):
    slow = machine(capacity, cores=2, encoder_fps={"H265": 20.0}, verify_fps={"H265": 50.0})
    p = capacity.plan(cams(4), tmp_path, duration=600, codec="H265", machine=slow)
    v = by_resource(p)
    assert v["encoder"].level == "red" and not v["encoder"].refuse
    assert not p.refused, "an insufficient PC is a warning; the user may proceed"
    assert any(word in v["encoder"].message.lower() for word in ("gpu", "h.264", "h264", "fewer", "resolution"))


def test_usb_controller_grouping(capacity, tmp_path):
    full = cams(4, w=2064, h=1552, fps=30.0)                # 4 x ~96 MB/s on one controller
    p = capacity.plan(full, tmp_path, duration=60, codec="FFV1", machine=machine(capacity))
    assert by_resource(p)["usb"].level == "red"
    assert "c0" in by_resource(p)["usb"].message


@pytest.mark.parametrize("rule,kw,dur", [
    ("a", dict(disk_free_bytes=10_000_000), 60),            # cannot hold one chunk + backlog
    ("b", dict(ram_available_bytes=1_000_000), 60),         # below the minimal single-camera pool
    ("c", dict(disk_free_bytes=50 << 30), 24 * 3600),       # fixed duration does not fit
])
def test_hard_refusals_are_only_rules_a_b_c(capacity, tmp_path, rule, kw, dur):
    p = capacity.plan(cams(1, w=2064, h=1552), tmp_path, duration=dur, codec="FFV1", machine=machine(capacity, **kw))
    assert p.refused
    assert any(v.refuse and f"({rule})" in v.message for v in p.verdicts)


def test_gpu_session_limit_warns(capacity, tmp_path):
    p = capacity.plan(cams(4), tmp_path, duration=600, codec="fakegpu", machine=machine(capacity, gpu_sessions=3))
    v = by_resource(p)["gpu_sessions"]
    assert v.level in {"warn", "red"} and not v.refuse and "cpu" in v.message.lower()


def test_override_is_logged(controller, make_rig, capacity):
    rig = make_rig(3, machine=machine(capacity, cores=1, encoder_fps={"FFV1": 5.0}, verify_fps={"FFV1": 5.0},
                                      usb_controllers={"c0": ["FAKE0001", "FAKE0002", "FAKE0003"]}))
    sess = controller(rig).open_session(vendor="basler")
    cams_ = [sess.add_camera(f"FAKE000{i}", subject_id=f"m{i}") for i in (1, 2, 3)]
    for c in cams_:
        c.configure(duration="00:00:02", codec="FFV1")
    plan = sess.preflight()
    assert any(v.level == "red" for v in plan.verdicts)
    sess.accept_warnings(plan)
    for c in cams_:
        c.start()
    r = cams_[0].wait_finished(timeout=600)
    group = json.loads((r.path.parent / "session_group.json").read_text())
    assert group["capacity"]["overridden"] is True
    assert group["capacity"]["verdicts"]


# ---------------------------------------------------------------- platform services

def test_services_report_honest_status(camrec):
    plat = __import__("camrec.platform", fromlist=["x"])
    svc = plat.services()
    assert SERVICES <= svc.keys()
    for name, st in svc.items():
        assert st.state in {"ok", "degraded", "unavailable"}, name
        if st.state != "ok":
            assert st.reason, f"{name} is {st.state} without a reason (no silent no-ops)"


def test_self_check_never_claims_ok_for_unavailable_service(cli, make_rig):
    data = json.loads(cli("self-check", "--json", env=make_rig(1).env).stdout)
    for name, st in data["services"].items():
        matching = [c for c in data["checks"] if c["name"] == name]
        if st["state"] != "ok" and matching:
            assert matching[0]["state"] != "ok", f"{name}: self-check says ok but service is {st['state']}"


def test_single_instance_lock(camrec, tmp_path):
    plat = __import__("camrec.platform", fromlist=["x"])
    a = plat.acquire_instance_lock(tmp_path / "lock")
    assert a is not None
    assert plat.acquire_instance_lock(tmp_path / "lock") is None
    a.release()
    assert plat.acquire_instance_lock(tmp_path / "lock") is not None


def test_path_keys_respect_case_sensitivity(camrec, tmp_path):
    enc = __import__("camrec.core.encode_service", fromlist=["x"])
    k1, k2 = enc.job_key(tmp_path / "Cam1" / "a.raw"), enc.job_key(tmp_path / "cam1" / "a.raw")
    if sys.platform.startswith("linux"):
        assert k1 != k2, "Cam1 and cam1 are different folders on Linux"


@pytest.mark.linux_only
def test_doctor_linux_dry_run(cli):
    proc = cli("doctor", "linux", "--dry-run")
    assert proc.returncode == 0
    out = proc.stdout
    assert "usbfs_memory_mb" in out and "udev" in out and "sudo" in out
    assert "2676" in out, "Basler vendor id in the udev rule"


@pytest.mark.linux_only
def test_linux_usbfs_check_in_self_check(cli, make_rig):
    data = json.loads(cli("self-check", "--json", env=make_rig(1).env).stdout)
    names = {c["name"] for c in data["checks"]}
    assert "usbfs_memory" in names


@pytest.mark.linux_only
def test_logind_inhibitor_held_while_recording(controller, make_rig):
    import subprocess
    rig = make_rig(1, clock="real")
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration="00:00:05", codec="FFV1")
    cam.start()
    out = subprocess.run(["systemd-inhibit", "--list"], capture_output=True, text=True).stdout
    cam.wait_finished(timeout=300)
    plat = __import__("camrec.platform", fromlist=["x"])
    if plat.services()["keep_awake"].state == "ok":
        assert "camrec" in out.lower()
