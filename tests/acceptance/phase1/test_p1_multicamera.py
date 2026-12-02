"""Phase 1 / Multi-camera: independent start/stop, isolation, mixed models, vendor lock, shared encoder
and RAM invariants (plan §5.2, §5.6, §7)."""
import time

import pytest

from helpers import metadata_rows, summary

pytestmark = pytest.mark.phase1


def a2a(testing, serial, **kw):
    base = dict(vendor="basler", model="a2A2048-114umBAS", width=64, height=48, fps=30.0,
                pixel_format="Mono8", tick_hz=1e9)
    base.update(kw)
    return testing.FakeCameraSpec(serial=serial, **base)


def test_independent_start_and_stop(controller, make_rig):
    rig = make_rig(3, clock="real")
    sess = controller(rig).open_session(vendor="basler")
    cams = [sess.add_camera(f"FAKE000{i}", subject_id=f"m{i}") for i in (1, 2, 3)]
    for c in cams:
        c.configure(duration=None, codec="FFV1")
    cams[0].start()
    time.sleep(1.0)
    cams[1].start()
    time.sleep(1.0)
    cams[0].stop()                      # camera 1 stops while 2 keeps going and 3 has not started
    cams[2].start()
    time.sleep(1.0)
    cams[1].stop()
    cams[2].stop()
    results = [c.wait_finished(timeout=300) for c in cams]
    assert len({r.path for r in results}) == 3, "one folder per camera"
    assert len({r.path.parent for r in results}) == 1, "same session folder"
    for r in results:
        assert r.stop_reason == "user"
        assert r.summary["joined"]["verified"] is True
        assert r.summary["frames"]["missing"] == 0


def test_unplugging_one_camera_does_not_affect_others(controller, make_rig):
    rig = make_rig(2, clock="real")
    sess = controller(rig).open_session(vendor="basler")
    c1 = sess.add_camera("FAKE0001", subject_id="m1")
    c2 = sess.add_camera("FAKE0002", subject_id="m2")
    for c in (c1, c2):
        c.configure(duration="00:00:08", codec="FFV1")
        c.start()
    time.sleep(2)
    rig.inject("FAKE0001", "disconnect", for_s=2.0)
    r1, r2 = c1.wait_finished(timeout=300), c2.wait_finished(timeout=300)
    assert r2.summary["frames"]["missing"] == 0 and r2.summary["joined"]["verified"]
    rows = metadata_rows(r1.path)
    assert len({r["segment"] for r in rows}) == 2, "reconnect starts a new segment"
    assert r1.summary["frames"]["missing"] > 0 and r1.summary["joined"]["verified"]


def test_mixed_basler_models_in_one_session(controller, testing, make_rig):
    cams = [a2a(testing, "FAKE0001"),
            a2a(testing, "FAKE0002", model="acA1920-40um", width=96, height=64, fps=40.0, tick_hz=1e9),
            a2a(testing, "FAKE0003", model="acA1300-60gm", width=80, height=60, fps=60.0, tick_hz=125e6,
                interface="gige")]
    rig = make_rig(cameras=cams)
    sess = controller(rig).open_session(vendor="basler")
    handles = [sess.add_camera(c.serial, subject_id=f"m{i}") for i, c in enumerate(cams)]
    for h in handles:
        h.configure(duration="00:00:04", codec="FFV1")
        h.start()
    results = [h.wait_finished(timeout=300) for h in handles]
    by_model = {r.summary["camera"]["model"]: r for r in results}
    assert set(by_model) == {"a2A2048-114umBAS", "acA1920-40um", "acA1300-60gm"}
    for model, fps in (("acA1920-40um", 40.0), ("acA1300-60gm", 60.0)):
        assert abs(by_model[model].summary["timing"]["measured_fps"] - fps) < 0.05
    gige = by_model["acA1300-60gm"].summary
    assert gige["descriptor"]["level_record"] in {"provisional", "inferred", "L2", "L3"}
    assert all(r.summary["joined"]["verified"] for r in results)


def test_vendor_lock(controller, testing, make_rig, errors):
    cams = [a2a(testing, "FAKE0001"),
            testing.FakeCameraSpec(serial="FLIR0001", vendor="flir", model="BFS-U3-16S2M", width=64,
                                   height=48, fps=30.0, pixel_format="Mono8", tick_hz=1e9)]
    rig = make_rig(cameras=cams)
    sess = controller(rig).open_session(vendor="basler")
    sess.add_camera("FAKE0001", subject_id="m1")
    with pytest.raises(errors.VendorMismatch):
        sess.add_camera("FLIR0001", subject_id="m2")
    listed = {d.serial: d for d in sess.available_cameras()}
    assert listed["FLIR0001"].selectable is False
    assert "vendor" in listed["FLIR0001"].reason.lower()


def test_subject_id_required(controller, make_rig, errors):
    sess = controller(make_rig(1)).open_session(vendor="basler")
    with pytest.raises(errors.SubjectRequired):
        sess.add_camera("FAKE0001", subject_id="")


def test_gpu_failure_on_one_camera_leaves_others_unmixed(controller, testing, make_rig):
    rig = make_rig(3, fake_gpu=True,
                   faults={"FAKE0001": testing.FaultPlan(gpu_fail_on_chunk=0)})
    sess = controller(rig).open_session(vendor="basler")
    cams = [sess.add_camera(f"FAKE000{i}", subject_id=f"m{i}") for i in (1, 2, 3)]
    for c in cams:
        c.configure(duration="00:00:04", codec="H264", encoder="fakegpu")
        c.start()
    # the session-wide question is asked once, non-modally; answer "use CPU for affected cameras"
    deadline = time.monotonic() + 120
    while not sess.decisions and time.monotonic() < deadline:
        time.sleep(0.2)
    assert len(sess.decisions) == 1, "one decision for the session, not one per camera"
    sess.decisions[0].answer("cpu")
    r = [c.wait_finished(timeout=300) for c in cams]
    assert r[0].summary["joined"]["mixed_encoders"] is True
    assert r[1].summary["joined"]["mixed_encoders"] is False
    assert r[2].summary["joined"]["mixed_encoders"] is False
    assert all(x.summary["joined"]["verified"] for x in r)
    for x in r[1:]:
        assert x.summary["encoder"]["name"] == "fakegpu", "scheduler must never substitute an encoder"


def test_ram_pools_all_locked_or_reported(controller, make_rig):
    rig = make_rig(3)
    sess = controller(rig).open_session(vendor="basler")
    cams = [sess.add_camera(f"FAKE000{i}", subject_id=f"m{i}") for i in (1, 2, 3)]
    for c in cams:
        c.configure(duration="00:00:02", codec="FFV1")
        c.start()
    states = [c.wait_finished(timeout=300).summary["ram_pool"]["lock"] for c in cams]
    assert all(s in {"locked", "partial", "unlocked"} for s in states)
    # cumulative accounting: if the first pool is locked, a later pool may not silently unlock it
    if states[0] == "locked":
        assert states[1] in {"locked", "partial"} and states[2] in {"locked", "partial"}


def test_session_group_file_and_recursive_layout(controller, make_rig):
    rig = make_rig(2)
    sess = controller(rig).open_session(vendor="basler")
    cams = [sess.add_camera(f"FAKE000{i}", subject_id=f"m{i}") for i in (1, 2)]
    for c in cams:
        c.configure(duration="00:00:02", codec="FFV1")
        c.start()
    r = [c.wait_finished(timeout=300) for c in cams]
    group_dir = r[0].path.parent
    assert (group_dir / "session_group.json").exists()
    assert summary(r[0].path)["camera"]["serial"] == "FAKE0001"
