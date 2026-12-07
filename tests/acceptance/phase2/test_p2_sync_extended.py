"""Phase 2 / RP2040 pack, camera-primary, clock-shared, mixed groups, closed-loop audit, illumination,
sync tests S4–S6, high speed (plan §6, §7.1, §12.6)."""
import pytest

from helpers import metadata_rows

pytestmark = pytest.mark.phase2


def wired_session(controller, testing, make_rig, n=2, board="rp2040", faults=None, **rig_kw):
    rig = make_rig(n, **rig_kw)
    dev = testing.SimulatedSyncDevice(board=board, rig=rig, faults=faults)
    sess = controller(rig).open_session(vendor="basler")
    serials = [f"FAKE000{i}" for i in range(1, n + 1)]
    for i, s in enumerate(serials, 1):
        sess.add_camera(s, subject_id=f"m{i}")
        dev.wire(s, trigger_line="Line2", exposure_line="Line3")
    return rig, dev, sess, serials


def test_rp2040_pack_caps(testing, make_rig):
    dev = testing.SimulatedSyncDevice(board="rp2040", rig=make_rig(1))
    caps = dev.hello_caps
    assert caps["tick_hz"] >= 1_000_000 and caps["hw_capture_inputs"] >= 4


@pytest.mark.parametrize("fault,location", [
    ("wire_cut", "wire"),               # pulse sent, camera never saw it
    ("overtrigger", "exposure_overlap"),  # camera ignored it (FrameTriggerMissed)
    ("usb_drop", "transport"),          # exposed, lost on the link
    ("host_stall", "host"),             # delivered, lost in the host
])
def test_closed_loop_audit_localises_loss(controller, testing, make_rig, fault, location):
    rig, dev, sess, serials = wired_session(controller, testing, make_rig, n=2)
    rig.schedule_fault("FAKE0001", fault, at_pulse=100, count=3)
    grp = sess.create_group(serials, clock="sync-device", sync_device=dev.url, rate_hz=30.0)
    grp.start(duration="00:00:10")
    r1, r2 = grp.wait_finished(timeout=600)
    audit = r1.summary["audits"]["closed_loop"]
    assert audit["pulses_sent"] == dev.total_pulses
    assert audit["losses"] == {location: 3}
    assert r2.summary["frames"]["missing"] == 0


def test_camera_primary_mode(controller, testing, make_rig):
    rig = make_rig(3)
    sess = controller(rig).open_session(vendor="basler")
    for i in (1, 2, 3):
        sess.add_camera(f"FAKE000{i}", subject_id=f"m{i}")
    rig.wire_primary("FAKE0001", output_line="Line3", secondaries={"FAKE0002": "Line1", "FAKE0003": "Line1"})
    grp = sess.create_group(["FAKE0001", "FAKE0002", "FAKE0003"], clock="camera-primary", primary="FAKE0001")
    grp.start(duration="00:00:03")
    results = grp.wait_finished(timeout=300)
    counts = {len(metadata_rows(r.path)) for r in results}
    assert len(counts) == 1, "one secondary frame per primary frame"


def test_clock_shared_independent_cameras_agree_on_pulse_index(controller, testing, make_rig):
    rig, dev, sess, serials = wired_session(controller, testing, make_rig, n=2)
    sess.share_clock(serials, sync_device=dev.url, rate_hz=30.0)
    c1, c2 = (sess.camera(s) for s in serials)
    c1.configure(duration="00:20:00", codec="FFV1")
    c2.configure(duration="00:05:00", codec="FFV1")
    c1.start()
    rig.advance_virtual_time(600.0)            # 10 min later
    c2.start()
    r1, r2 = c1.wait_finished(timeout=1800), c2.wait_finished(timeout=1800)
    t1 = {int(r["pulse_index"]): int(r["frame_time_ns"]) for r in metadata_rows(r1.path)}
    overlap = [int(r["pulse_index"]) for r in metadata_rows(r2.path) if int(r["pulse_index"]) in t1]
    assert len(overlap) > 1000, "both cameras share the device's pulse numbering"


def test_synced_group_and_independent_camera_in_one_session(controller, testing, make_rig):
    rig, dev, sess, serials = wired_session(controller, testing, make_rig, n=3)
    grp = sess.create_group(serials[:2], clock="sync-device", sync_device=dev.url, rate_hz=30.0)
    solo = sess.camera(serials[2])
    solo.configure(duration="00:00:03", codec="FFV1")
    grp.start(duration="00:00:03")
    solo.start()
    assert all(r.summary["joined"]["verified"] for r in grp.wait_finished(timeout=300))
    assert solo.wait_finished(timeout=300).summary["joined"]["verified"]


def test_device_ttl_edges_logged_with_microseconds(controller, testing, make_rig):
    rig, dev, sess, serials = wired_session(controller, testing, make_rig, n=1)
    sess.camera(serials[0]).configure(duration="00:00:03", codec="FFV1",
                                      device_ttl_inputs={"reward": 5})
    dev.schedule_input_edges(5, at_s=[0.5, 0.75, 1.25])
    grp = sess.create_group(serials, clock="sync-device", sync_device=dev.url, rate_hz=30.0)
    grp.start(duration="00:00:03")
    (r,) = grp.wait_finished(timeout=300)
    import csv
    rows = list(csv.DictReader((r.path.parent / "sync_events.csv").open()))
    edges = [x for x in rows if x["kind"] == "E" and x["name"] == "reward"]
    assert len(edges) == 3 and all(int(x["t_us"]) > 0 for x in edges)


def test_illumination_pattern_logged_per_frame(controller, testing, make_rig):
    rig, dev, sess, serials = wired_session(controller, testing, make_rig, n=1)
    grp = sess.create_group(serials, clock="sync-device", sync_device=dev.url, rate_hz=30.0,
                            illum_out={"output": 6, "lead_us": 200, "width_us": 5000, "pattern": "AB"})
    grp.start(duration="00:00:02")
    (r,) = grp.wait_finished(timeout=300)
    states = [row["illum_state"] for row in metadata_rows(r.path)]
    assert states[:4] == ["A", "B", "A", "B"]


def test_full_sync_qualification_s1_to_s6(models, testing, make_rig):
    rig = make_rig(1)
    dev = testing.SimulatedSyncDevice(board="rp2040", rig=rig)
    dev.wire("FAKE0001", trigger_line="Line2", exposure_line="Line3", ttl_line="Line1")
    q = models.qualify("FAKE0001", scope="sync", env=rig.env, sync_device=dev.url,
                       roles=["trigger_in", "exposure_out", "ttl_in"])
    assert all(q.tests[f"S{i}"] == "pass" for i in range(1, 7)), q.tests
    assert q.level == "L3" and "ttl_in" in q.roles


@pytest.mark.slow
def test_high_speed_500fps_two_cameras(controller, testing, make_rig):
    cams = [testing.FakeCameraSpec(serial=f"FAKE000{i}", vendor="basler", model="a2A2048-114umBAS",
                                   width=128, height=64, fps=500.0, pixel_format="Mono8", tick_hz=1e9)
            for i in (1, 2)]
    rig = make_rig(cameras=cams, clock="real")
    dev = testing.SimulatedSyncDevice(board="rp2040", rig=rig)
    sess = controller(rig).open_session(vendor="basler")
    for i, c in enumerate(cams, 1):
        sess.add_camera(c.serial, subject_id=f"m{i}")
        dev.wire(c.serial, trigger_line="Line2", exposure_line="Line3")
    grp = sess.create_group([c.serial for c in cams], clock="sync-device", sync_device=dev.url, rate_hz=500.0)
    grp.start(duration="00:01:00")
    for r in grp.wait_finished(timeout=1800):
        assert r.summary["frames"]["missing"] == 0 and r.summary["joined"]["verified"]
