"""Recordings from a (simulated) PiOpsin network camera: an outage delays frames, it does not lose them.

Each test records through a proxy that breaks the connection, then compares the finished video with the pixels the
camera produced, frame by frame.
"""

from __future__ import annotations

import csv
import json
import os
import secrets
import subprocess
import time

import numpy as np
import pytest

pytest.importorskip("piopsin")

from piopsin.faults import FaultProxy  # noqa: E402
from piopsin.server.buffer import Limits  # noqa: E402
from piopsin.server.service import CameraService, Config  # noqa: E402
from piopsin.sim import SimSource  # noqa: E402

from camrec.controller import Controller  # noqa: E402

W, H, FPS = 96, 64, 50


class Rig:
    def __init__(self, tmp_path, ram=64 << 20):
        self.tmp = tmp_path
        self.serial = secrets.token_hex(4).upper()      # camrec locks cameras by serial, and tests run in parallel
        self.source = SimSource(serial=self.serial, width=W, height=H, model="IMX296-M/Pi3B+")
        self.limits = Limits(ram_bytes=ram)
        self.service = self.new_service()
        self.proxy = FaultProxy(self.service.port)
        self.env = {"CAMREC_PIOPSIN_HOSTS": f"127.0.0.1:{self.proxy.port}"}
        self.ctl = Controller(output_dir=tmp_path / "out", env=self.env)
        self.session = self.ctl.open_session(vendor="piopsin", codec="FFV1")
        self.cam = self.session.add_camera(self.serial, "mouse-01")

    def new_service(self, port=0):
        s = CameraService(self.source, Config(host="127.0.0.1", port=port, limits=self.limits, discovery=False))
        s.start()
        return s

    def start(self, **config):
        self.cam.configure(**{"duration": "free", "fps": FPS, "exposure_us": 1000, **config})
        self.cam.start()
        return self.cam.recording

    def close(self):
        self.proxy.restore()
        self.ctl.close(timeout=30)
        self.proxy.close()
        self.service.close()


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.close()


def wait_for(condition, timeout=20.0, what="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def recorded(rec, n):
    wait_for(lambda: rec.stats.acquired >= n, what=f"{n} frames")


def rows(result):
    path = next(result.path.glob("*metadata*.csv"), None) or next(p for p in result.path.rglob("*.csv")
                                                                 if "frame_id" in p.read_text()[:2000])
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def video(rig, result):
    joined = result.path / result.summary["joined"]["path"]
    raw = subprocess.run([rig.ctl.tools["ffmpeg"], "-loglevel", "error", "-i", str(joined), "-f", "rawvideo", "-pix_fmt",
                          "gray", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, H, W)


def assert_nothing_lost(rig, result):
    s = result.summary
    assert s["joined"]["verified"] is True
    assert s["frames"]["missing"] == 0, s["frames"]
    ids = [int(r["frame_id"]) for r in rows(result)]
    assert ids == list(range(len(ids)))
    images = video(rig, result)
    assert len(images) == len(ids) == s["frames"]["recorded"]
    for frame_id, image in zip(ids, images, strict=True):
        assert np.array_equal(image, rig.source.pixels(frame_id)), f"frame {frame_id} differs"


def assert_recorded_until(result, camera_ns):
    """By the time each frame carries: on a busy computer the simulated camera hands frames over a little late."""
    late = (int(rows(result)[-1]["camera_timestamp_ticks"]) - camera_ns) / 1e9 * FPS
    assert abs(late) <= 3, f"the last frame is {late:.1f} frames away from the moment of the stop"


def events(result):
    return [json.loads(line).get("attributes", {}).get("event") or json.loads(line).get("body")
            for p in result.path.glob("events.jsonl") for line in p.read_text().splitlines()]


def test_camera_is_found_and_described(rig):
    [info] = [d for d in rig.ctl.enumerate() if d.serial == rig.serial]
    assert (info.vendor, info.model, info.interface, info.route) == ("piopsin", "IMX296-M/Pi3B+", "network", "piopsin")
    assert rig.cam.match.descriptor.id == "piopsin/IMX296-M"


def test_fixed_duration_is_frame_exact(rig):
    rig.start(duration="00:00:02")
    result = rig.cam.wait_finished(60)
    assert result.stop_reason == "duration_reached"
    assert result.summary["frames"]["recorded"] == 2 * FPS
    assert_nothing_lost(rig, result)


def test_outage_in_the_middle_loses_nothing(rig):
    """Longer than camrec's 3 s stall limit, after which it would give up on any other camera."""
    rec = rig.start()
    recorded(rec, 50)
    rig.proxy.cut(refuse=True)
    time.sleep(5)
    assert rec.flow().state == "link_down"
    assert rec.stats.disconnects == 0
    rig.proxy.restore()
    recorded(rec, 350)
    rig.cam.stop()
    result = rig.cam.wait_finished(60)
    assert result.stop_reason == "user"
    assert_nothing_lost(rig, result)
    assert result.summary["acquisition"]["disconnects"] == 0
    log = events(result)
    assert "link_down" in log and "link_restored" in log


def test_stop_during_an_outage_waits_for_the_rest(rig):
    rec = rig.start()
    recorded(rec, 50)
    rig.proxy.cut(refuse=True)
    time.sleep(2)
    rig.cam.stop()
    stopped_ns = rig.source.clock_ns()
    time.sleep(2)
    assert rec.state == "stopping" and not rec.stop_requested.is_set()
    rig.proxy.restore()
    result = rig.cam.wait_finished(60)
    assert result.stop_reason == "user"
    assert_nothing_lost(rig, result)
    assert_recorded_until(result, stopped_ns)


def test_duration_ends_during_an_outage(rig):
    """camrec's host-clock backup would end the recording 2 s after its time; the late frames must still count."""
    rec = rig.start(duration="00:00:03")
    recorded(rec, 50)
    rig.proxy.cut(refuse=True)
    time.sleep(6)
    rig.proxy.restore()
    result = rig.cam.wait_finished(60)
    assert result.stop_reason == "duration_reached"
    assert result.summary["frames"]["recorded"] == 3 * FPS
    assert_nothing_lost(rig, result)


def test_unplugged_cable_and_damaged_data(rig):
    rec = rig.start()
    recorded(rec, 30)
    rig.proxy.stall()
    time.sleep(4)
    rig.proxy.cut()
    rig.proxy.restore()
    recorded(rec, 200)
    rig.proxy.corrupt()
    recorded(rec, 300)
    rig.cam.stop()
    assert_nothing_lost(rig, rig.cam.wait_finished(60))


def test_host_times_are_those_of_the_capture(rig):
    """The host time columns of a frame that waited in the camera's buffer must not say when it arrived."""
    rec = rig.start()
    recorded(rec, 50)
    rig.proxy.cut(refuse=True)
    time.sleep(2)
    rig.proxy.restore()
    recorded(rec, 250)
    rig.cam.stop()
    result = rig.cam.wait_finished(60)
    t = np.array([int(r["system_time_ns"]) for r in rows(result)]) / 1e9
    assert np.abs(np.diff(t) - 1 / FPS).max() < 0.015


def test_full_buffer_is_counted_as_camera_loss(tmp_path):
    r = Rig(tmp_path, ram=600_000)
    try:
        rec = r.start(stream_format="raw")
        recorded(rec, 50)
        r.proxy.cut(refuse=True)
        time.sleep(5)
        r.proxy.restore()
        n = rec.stats.acquired
        recorded(rec, n + 150)
        r.cam.stop()
        result = r.cam.wait_finished(60)
        s = result.summary["frames"]
        ids = [int(x["frame_id"]) for x in rows(result)]
        assert s["missing"] == ids[-1] + 1 - len(ids) > 50
        assert s["lost_by_cause"]["camera"] == s["missing"]
        for frame_id, image in zip(ids, video(r, result), strict=True):
            assert np.array_equal(image, r.source.pixels(frame_id))
    finally:
        r.close()


def test_power_cut_at_the_camera(rig):
    """The camera restarts: what it held is gone, so the gap is counted and the recording continues."""
    rec = rig.start()
    recorded(rec, 60)
    port = rig.service.port
    rig.service.kill()
    rig.proxy.cut()
    time.sleep(1.5)
    rig.service = rig.new_service(port)
    wait_for(lambda: rec.stats.reconnects == 1, 30, "camrec to reconnect")
    n = rec.stats.acquired
    recorded(rec, n + 50)
    rig.cam.stop()
    result = rig.cam.wait_finished(60)
    s = result.summary
    assert s["joined"]["verified"] is True
    assert s["frames"]["lost_by_cause"]["transport"] >= 40
    assert {r["segment"] for r in rows(result)} == {"0", "1"}


def test_waiting_for_a_dead_camera_can_be_given_up(rig):
    rec = rig.start()
    recorded(rec, 50)
    rig.proxy.cut(refuse=True)
    time.sleep(2)
    rig.cam.stop()
    time.sleep(0.5)
    assert rec.draining is not None
    assert rec.give_up_waiting()
    result = rig.cam.wait_finished(60)
    assert result.summary["joined"]["verified"] is True
    assert result.summary["frames"]["recorded"] >= 50


class Pins:
    """The camera's GPIO header, driven by the test. Edges carry the time of the camera's clock, as real ones do."""

    def __init__(self, clock_ns):
        self.clock_ns = clock_ns

    def open(self, lines, on_edge):
        self.on_edge = on_edge
        return {}

    def drive(self, gpio, high):
        at = self.clock_ns()
        self.on_edge(gpio, high, at)
        return at

    def write(self, gpio, high):
        pass

    def close(self):
        pass


def with_lines(rig, *lines):
    pins = Pins(rig.source.clock_ns)
    rig.service._pins = lambda: pins
    rig.service._set_lines(list(lines))
    return pins


def test_ttl_line_starts_and_stops_the_recording(rig):
    pins = with_lines(rig, {"gpio": 17, "action": "start-stop-level"})
    rec = rig.start(ttl_start=True)
    time.sleep(4)
    assert rec.state == "recording" and rec.stats.acquired == 0 and rec.stats.disconnects == 0
    assert rec.flow().state == "waiting", "longer than the stall limit, and no camera was given up"
    began = pins.drive(17, True)
    time.sleep(1.0)
    high_s = (pins.drive(17, False) - began) / 1e9          # a busy computer sleeps longer than asked
    result = rig.cam.wait_finished(60)
    assert result.stop_reason == "ttl"
    s = result.summary
    assert s["joined"]["verified"] is True and s["frames"]["missing"] == 0
    assert abs(s["frames"]["recorded"] - high_s * FPS) <= 2
    ids = [int(r["frame_id"]) for r in rows(result)]
    for frame_id, image in zip(ids, video(rig, result), strict=True):
        assert np.array_equal(image, rig.source.pixels(frame_id))


def test_ttl_start_without_a_line_is_explained(rig):
    with pytest.raises(Exception, match="start and stop the recording"):
        rig.start(ttl_start=True)


def test_stopping_an_armed_camera_that_never_started(rig):
    with_lines(rig, {"gpio": 17, "action": "start-stop-level"})
    rig.start(ttl_start=True)
    time.sleep(1.0)
    rig.cam.stop()
    result = rig.cam.wait_finished(60)
    assert result.summary["frames"]["recorded"] == 0 and result.summary["frames"]["missing"] == 0


def test_line_state_is_recorded_with_every_frame(rig):
    pins = with_lines(rig, {"gpio": 27, "action": "event"})
    rec = rig.start()
    recorded(rec, 20)
    pins.drive(27, True)
    recorded(rec, 60)
    rig.cam.stop()
    states = [r["line_status"] for r in rows(rig.cam.wait_finished(60))]
    assert states[0] == "0" and states[-1] == "1" and states == sorted(states)


def test_line_roles_need_a_qualified_camera(rig):
    """camrec's rule for every camera: electrical and timing roles only after a bench test."""
    with pytest.raises(Exception, match="L3 qualification"):
        rig.cam.configure(clock="external", roles={"trigger_in": "GPIO17"})


def test_roles_are_written_to_the_camera(rig):
    from camrec.drivers import base

    with_lines(rig, {"gpio": 5, "action": "recording"})
    h = rig.session.driver().open(rig.serial)
    h.lock_fixed()
    h.configure_io(base.IoConfig(roles={"trigger_in": "GPIO17"}))
    assert {(line.gpio, line.action) for line in rig.service.lines.lines} == {(5, "recording"), (17, "trigger")}
    h.close()


def test_camera_in_use_elsewhere_is_named(rig):
    from piopsin.client import Camera

    other = Camera("127.0.0.1", rig.service.port, name="bench PC")
    other.open()
    try:
        with pytest.raises(Exception, match="bench PC"):
            rig.start()
    finally:
        other.close()


@pytest.mark.slow
@pytest.mark.skipif(os.environ.get("CAMREC_TEST_SLOW") != "1", reason="two minutes long: set CAMREC_TEST_SLOW=1")
def test_minute_long_outages(rig):
    """One in the middle of a recording, and one that the stop falls into."""
    rec = rig.start()
    recorded(rec, 100)
    rig.proxy.cut(refuse=True)
    time.sleep(60)
    assert rec.flow().state == "link_down"
    rig.proxy.restore()
    recorded(rec, 3200)
    rig.proxy.cut(refuse=True)
    time.sleep(5)
    rig.cam.stop()
    stopped_ns = rig.source.clock_ns()
    time.sleep(55)
    rig.proxy.restore()
    result = rig.cam.wait_finished(120)
    assert_nothing_lost(rig, result)
    assert_recorded_until(result, stopped_ns)
