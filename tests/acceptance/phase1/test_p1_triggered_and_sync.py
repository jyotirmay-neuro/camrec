"""Phase 1 / Camera I/O, external clock, SyncLink v1 and synced groups via the Arduino pack
(plan §6.2, §6.4–§6.6, §7.7)."""
import time

import pytest

from helpers import metadata_rows

pytestmark = pytest.mark.phase1


# ---------------------------------------------------------------- external clock (no communication)

def external_cam(controller, rig, duration="00:00:20"):
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration=duration, clock="external", codec="FFV1", roles={"trigger_in": "Line2"})
    return cam


def test_external_pulses_equal_frames(controller, make_rig):
    rig = make_rig(1, external_pulses={"rate_hz": 30.0})
    cam = external_cam(controller, rig, duration="00:00:05")
    cam.start()
    res = cam.wait_finished(timeout=300)
    rows = metadata_rows(res.path)
    pulses = [int(r["pulse_index"]) for r in rows]
    assert pulses == list(range(pulses[0], pulses[0] + len(pulses))), "frame k == pulse k"
    assert res.summary["frames"]["missing"] == 0
    assert "camera_trigger_counter" in res.summary["audits"]["ran"] or \
           "camera_trigger_counter" in res.summary["audits"]["not_run"]


def test_missed_triggers_and_pause_are_accounted(controller, make_rig):
    rig = make_rig(1, external_pulses={"rate_hz": 30.0, "pauses": [(5.0, 10.0)], "missing": [40, 41, 42]})
    cam = external_cam(controller, rig)
    cam.start()
    s = cam.wait_finished(timeout=300).summary
    assert s["frames"]["lost_by_cause"]["missed_trigger"] == 3
    assert s["frames"]["missing"] == 3, "a deliberate pause is not a loss"
    assert s["timing"]["cfr_ok"] is False
    assert abs(s["timing"]["measured_fps"] - 30.0) < 0.05, "pause must not drag measured_fps down"
    assert s["joined"]["verified"] is True


def test_no_trigger_source_is_reported_not_hung(controller, make_rig, errors):
    rig = make_rig(1)                                     # no external pulses at all
    cam = external_cam(controller, rig, duration="00:00:05")
    with pytest.raises(errors.RefusedByPreflight) as exc:
        cam.start(wait_for_trigger_s=2.0)
    assert "no trigger" in str(exc.value).lower()
    cam.start(start_anyway=True)                          # "start anyway, wait for trigger"
    rig.start_external_pulses(rate_hz=30.0)
    assert cam.wait_finished(timeout=300).summary["joined"]["verified"]


def test_ttl_line_status_recorded(controller, make_rig):
    rig = make_rig(1)
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration="00:00:03", codec="FFV1", roles={"ttl_in": "Line3"})
    rig.schedule_line_toggles("FAKE0001", "Line3", at_frames=[10, 20])
    cam.start()
    rows = metadata_rows(cam.wait_finished(timeout=300).path)
    bits = [int(r["line_status"]) for r in rows]
    assert bits[9] != bits[10] and bits[19] != bits[20]


def test_line_budget_enforced(controller, make_rig, errors):
    rig = make_rig(1)
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    with pytest.raises(errors.ProfileError):
        cam.configure(roles={"trigger_in": "Line2", "exposure_out": "Line2"})     # one line, two roles
    with pytest.raises(errors.ProfileError):
        cam.configure(roles={"exposure_out": "Line1"})                            # Line1 is input-only


# ---------------------------------------------------------------- SyncLink v1 protocol

def test_synclink_framing_roundtrip(synclink):
    line = synclink.encode(7, "P", 12, 400000)
    msg = synclink.parse(line)
    assert (msg.seq, msg.kind, list(map(int, msg.fields))) == (7, "P", [12, 400000])
    assert line.endswith(b"\n") and b"*" in line


def test_synclink_rejects_bad_crc(synclink):
    line = bytearray(synclink.encode(1, "P", 1, 1))
    line[2] ^= 0x01
    with pytest.raises(synclink.FramingError):
        synclink.parse(bytes(line))


def test_synclink_crc8_known_vector(synclink):
    # CRC-8/SMBUS (poly 0x07, init 0x00) of b"123456789" is 0xF4: the protocol's normative CRC
    assert synclink.crc8(b"123456789") == 0xF4


def group_session(controller, rig, dev, n=2, duration="00:00:05", rate=30.0):
    sess = controller(rig).open_session(vendor="basler")
    serials = [f"FAKE000{i}" for i in range(1, n + 1)]
    for i, s in enumerate(serials, 1):
        sess.add_camera(s, subject_id=f"m{i}")
        dev.wire(s, trigger_line="Line2", exposure_line="Line3")
    grp = sess.create_group(serials, clock="sync-device", sync_device=dev.url, rate_hz=rate)
    return sess, grp


def test_synced_group_counts_agree(controller, testing, make_rig):
    rig = make_rig(2)
    dev = testing.SimulatedSyncDevice(board="avr", rig=rig)
    sess, grp = group_session(controller, rig, dev)
    grp.start(duration="00:00:05")
    results = grp.wait_finished(timeout=300)
    pulses_sent = dev.total_pulses
    for r in results:
        rows = metadata_rows(r.path)
        assert len(rows) == pulses_sent, "device pulses == frames on every camera"
        assert int(rows[0]["pulse_index"]) == 0, "first frame carries the expected counter"
        assert r.stop_reason == "duration_reached"
    ends = {int(metadata_rows(r.path)[-1]["pulse_index"]) for r in results}
    assert len(ends) == 1, "synced group stops on the same pulse index"
    assert (results[0].path.parent / "sync_events.csv").exists()


def test_synced_group_of_mixed_models(controller, testing, make_rig):
    cams = [testing.FakeCameraSpec(serial="FAKE0001", vendor="basler", model="a2A2048-114umBAS",
                                   width=64, height=48, fps=30.0, pixel_format="Mono8", tick_hz=1e9),
            testing.FakeCameraSpec(serial="FAKE0002", vendor="basler", model="a2A1920-160umBAS",
                                   width=64, height=48, fps=30.0, pixel_format="Mono8", tick_hz=1e9)]
    rig = make_rig(cameras=cams)
    dev = testing.SimulatedSyncDevice(board="avr", rig=rig)
    sess, grp = group_session(controller, rig, dev)
    matrix = grp.compatibility()
    assert {row.serial for row in matrix} == {"FAKE0001", "FAKE0002"}
    grp.start(duration="00:00:03")
    assert all(r.summary["joined"]["verified"] for r in grp.wait_finished(timeout=300))


def test_handshake_order_and_pulses_off_while_arming(controller, testing, make_rig):
    rig = make_rig(2)
    dev = testing.SimulatedSyncDevice(board="avr", rig=rig)
    sess, grp = group_session(controller, rig, dev)
    grp.start(duration="00:00:02")
    grp.wait_finished(timeout=300)
    log = dev.host_commands                        # commands in the order the host sent them
    kinds = [c.kind for c in log]
    assert kinds.index("HELLO") < kinds.index("ARM") < kinds.index("RUN") < kinds.index("STOP")
    assert dev.pulses_before_all_cameras_armed == 0


def test_device_reset_mid_run_ends_synced_segment(controller, testing, make_rig):
    rig = make_rig(2)
    dev = testing.SimulatedSyncDevice(board="avr", rig=rig, faults={"reset_at_pulse": 60})
    sess, grp = group_session(controller, rig, dev)
    grp.start(duration="00:00:05")
    results = grp.wait_finished(timeout=300)
    assert any(e["attributes"]["event"] == "SYNC_DEVICE_RESET"
               for e in _events(results[0].path.parent))


def test_dropped_sync_lines_are_replayed_or_logged(controller, testing, make_rig):
    rig = make_rig(2)
    dev = testing.SimulatedSyncDevice(board="avr", rig=rig, faults={"drop_lines": [30, 31, 32]})
    sess, grp = group_session(controller, rig, dev)
    grp.start(duration="00:00:03")
    results = grp.wait_finished(timeout=300)
    events = {e["attributes"]["event"] for e in _events(results[0].path.parent)}
    assert "sync_log_gap" in events or "sync_replayed" in events
    for r in results:
        assert len(metadata_rows(r.path)) == dev.total_pulses, "counts stay exact from device totals"


def test_protocol_major_mismatch_refused(controller, testing, make_rig, errors):
    rig = make_rig(1)
    dev = testing.SimulatedSyncDevice(board="avr", rig=rig, caps={"protocol_major": 2})
    sess, grp = group_session(controller, rig, dev, n=1)
    with pytest.raises(errors.RefusedByPreflight):
        grp.start(duration="00:00:02")


def test_start_stop_ttl_with_armed_state(controller, testing, make_rig):
    rig = make_rig(1)
    dev = testing.SimulatedSyncDevice(board="avr", rig=rig)
    sess = controller(rig).open_session(vendor="basler")
    cam = sess.add_camera("FAKE0001", subject_id="m1")
    dev.wire("FAKE0001", trigger_line="Line2", exposure_line="Line3")
    cam.configure(duration=None, clock="free-run", codec="FFV1",
                  start_stop_in={"device": dev.url, "input": 4, "mode": "level"})
    cam.arm()
    time.sleep(1.0)
    dev.set_input(4, True)                     # behaviour box raises the line: record
    time.sleep(2.0)
    dev.set_input(4, False)                    # line low: stop
    res = cam.wait_finished(timeout=300)
    s = res.summary
    assert s["frames"]["armed_discarded"] > 0
    assert s["frames"]["missing"] == 0, "armed frames are never a loss"
    assert s["stop_reason"] == "ttl"


def test_flash_refuses_wrong_checksum(cli, testing, make_rig, tmp_path):
    rig = make_rig(1)
    dev = testing.SimulatedSyncDevice(board="avr", rig=rig)
    tampered = tmp_path / "tampered.hex"
    tampered.write_text(":00000001FF\n")               # valid Intel-HEX syntax, wrong content
    proc = cli("flash", "--pack", "synclink-avr", "--port", dev.url, "--firmware", tampered, env=rig.env)
    assert proc.returncode != 0
    assert "sha256" in (proc.stderr + proc.stdout).lower()


def _events(folder):
    import json
    return [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines() if line.strip()]
