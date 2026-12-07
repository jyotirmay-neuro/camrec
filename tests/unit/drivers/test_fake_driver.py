"""The fake camera driver: CameraDriver/CameraHandle contract over the fake rig (Phase 1 Task 3).

The full driver conformance suite (also run against the Basler driver) arrives with Task 7; these tests pin
the fake's own behaviour: virtual clock, faults, segments, removal and release semantics.
"""
import subprocess
import sys
import time

import numpy as np
import pytest

from camrec.drivers import base, get_driver
from camrec.drivers.fake import FakeDriver
from camrec.testing import FakeCameraSpec, FakeRig, FaultPlan


def rig_with(tmp_path, clock="virtual", faults=None, **spec):
    base_spec = dict(serial="FAKE0001", width=32, height=24, fps=30.0)
    base_spec.update(spec)
    return FakeRig(cameras=[FakeCameraSpec(**base_spec),
                            FakeCameraSpec(serial="FLIR0001", vendor="flir", model="BFS-U3-16S2M")],
                   faults=faults or {}, clock=clock, workdir=tmp_path / "rig")


def open_started(rig, serial="FAKE0001", metadata=None):
    drv = FakeDriver(env=rig.env)
    h = drv.open(serial)
    h.apply(base.ImageSettings(fps=None))
    h.enable_metadata(metadata or set(base.MetaField))
    h.start(buffers_bytes=1 << 20)
    return drv, h


def grab(h, n, timeout_s=2.0):
    out = []
    while len(out) < n:
        r = h.retrieve(timeout_s)
        if isinstance(r, base.Frame):
            out.append((r.meta, r.pixels.copy()))
            r.release()
        elif isinstance(r, base.GrabFailed):
            out.append((r, None))
        else:
            raise AssertionError(f"unexpected {r!r}")
    return out


def test_registry_selects_fake_when_rig_present(tmp_path):
    rig = rig_with(tmp_path)
    assert isinstance(get_driver("basler", env=rig.env), FakeDriver)
    assert isinstance(get_driver("flir", env=rig.env), FakeDriver)


def test_enumerate_lists_every_vendor_with_identity(tmp_path):
    infos = {d.serial: d for d in FakeDriver(env=rig_with(tmp_path).env).enumerate()}
    assert infos["FAKE0001"].vendor == "basler" and infos["FAKE0001"].model == "a2A2048-114umBAS"
    assert infos["FLIR0001"].vendor == "flir"
    assert infos["FAKE0001"].route == "fake" and infos["FAKE0001"].interface == "usb3"


def test_capabilities_are_read_from_the_device(tmp_path):
    drv = FakeDriver(env=rig_with(tmp_path).env)
    caps = drv.open("FAKE0001").caps
    assert (caps.width_max, caps.height_max) == (32, 24)
    assert "Mono8" in caps.pixel_formats
    assert base.MetaField.FRAME_ID in caps.metadata and caps.tick_hz == 1e9


def test_apply_reads_back(tmp_path):
    h = FakeDriver(env=rig_with(tmp_path).env).open("FAKE0001")
    applied = h.apply(base.ImageSettings(exposure_us=8000.0, gain_db=2.5, fps=25.0, roi=(4, 2, 16, 12)))
    assert applied.values["exposure_us"] == 8000.0 and applied.values["gain_db"] == 2.5
    assert applied.values["fps"] == 25.0 and applied.values["roi"] == (4, 2, 16, 12)
    assert h.lock_fixed() == []


def test_virtual_clock_is_fast_and_camera_timed(tmp_path):
    _, h = open_started(rig_with(tmp_path))
    t0 = time.monotonic()
    frames = grab(h, 300)
    assert time.monotonic() - t0 < 5.0, "virtual clock must not pace at 30 fps"
    ts = [m.camera_ts_ticks for m, _ in frames]
    assert (ts[-1] - ts[0]) == round(1e9 / 30.0 * 299)      # exact camera time, rounded once
    assert [m.frame_id for m, _ in frames] == list(range(300))
    assert all(m.segment == 0 and m.tick_hz == 1e9 for m, _ in frames)


def test_real_clock_paces_frames(tmp_path):
    _, h = open_started(rig_with(tmp_path, clock="real"))
    t0 = time.monotonic()
    grab(h, 16)
    assert time.monotonic() - t0 >= 0.45


def test_clock_ppm(tmp_path):
    _, h = open_started(rig_with(tmp_path, clock_ppm=50.0))
    a, b = grab(h, 2)
    assert b[0].camera_ts_ticks - a[0].camera_ts_ticks == round(1e9 / (30.0 * (1 + 50e-6)))


def test_metadata_is_none_when_not_enabled(tmp_path):
    _, h = open_started(rig_with(tmp_path), metadata={base.MetaField.FRAME_ID})
    (m, _), = grab(h, 1)
    assert m.frame_id == 0
    assert m.exposure_us is None and m.gain_db is None and m.line_status is None


def test_release_invalidates_pixels(tmp_path):
    _, h = open_started(rig_with(tmp_path))
    r = h.retrieve(2.0)
    assert isinstance(r, base.Frame) and r.pixels.shape == (24, 32) and r.pixels.dtype == np.uint8
    r.release()
    with pytest.raises(base.ReleasedFrameError):
        _ = r.pixels


def test_dropped_frames_skip_frame_id_and_are_counted(tmp_path):
    rig = rig_with(tmp_path, faults={"FAKE0001": FaultPlan(drop_frame_ids=[5, 6])})
    _, h = open_started(rig)
    ids = [m.frame_id for m, _ in grab(h, 6)]
    assert ids == [0, 1, 2, 3, 4, 7]
    assert h.stats().camera_dropped == 2


def test_host_stall_overflows_the_camera_buffer(tmp_path):
    rig = rig_with(tmp_path, faults={"FAKE0001": FaultPlan(host_stall_s_at_frame=(10, 1.0))})
    _, h = open_started(rig)
    frames = grab(h, 30)
    ids = [m.frame_id for m, _ in frames]
    blocks = [m.block_id for m, _ in frames]
    lost = ids[-1] - ids[0] + 1 - len(ids)
    assert lost == 30 - h.camera_buffer_frames, "a 1 s stall at 30 fps loses what the camera cannot buffer"
    assert blocks == list(range(30)), "dropped inside the camera: BlockID stays continuous"
    assert ids[:11 + h.camera_buffer_frames] == list(range(11 + h.camera_buffer_frames)), \
        "the camera keeps the oldest frames and drops new ones once its buffer is full"
    assert h.stats().camera_dropped == lost


def test_disconnect_then_reconnect_starts_a_new_segment(tmp_path):
    rig = rig_with(tmp_path, faults={"FAKE0001": FaultPlan(disconnect_after_frames=5, reconnect_after_s=0.3)})
    drv, h = open_started(rig)
    removed = []
    h.on_removed(lambda: removed.append(True))
    grab(h, 5)
    with pytest.raises(base.DeviceLost):
        h.retrieve(1.0)
    assert removed == [True]
    time.sleep(0.4)
    assert "FAKE0001" in {d.serial for d in drv.enumerate()}
    h.reopen()
    h.start(buffers_bytes=1 << 20)
    (m, _), = grab(h, 1)
    assert m.segment == 1 and m.tick_reset is True and m.frame_id == 0


def test_runtime_disconnect_injected_by_rig(tmp_path):
    rig = rig_with(tmp_path)
    _, h = open_started(rig)
    grab(h, 3)
    rig.inject("FAKE0001", "disconnect", for_s=0.2)
    with pytest.raises(base.DeviceLost):
        for _ in range(50):
            h.retrieve(0.5)


def test_crash_after_frames_kills_the_process(tmp_path):
    rig = rig_with(tmp_path, faults={"FAKE0001": FaultPlan(crash_after_frames=3)})
    code = ("import sys; from camrec.drivers.fake import FakeDriver; from camrec.drivers import base; "
            "from camrec.testing import FakeRig; rig = FakeRig.load(sys.argv[1]); "
            "h = FakeDriver(env=rig.env).open('FAKE0001'); h.start(1 << 20); "
            "[h.retrieve(1.0).release() for _ in range(10)]; print('survived')")
    proc = subprocess.run([sys.executable, "-c", code, str(rig.path)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 70 and "survived" not in proc.stdout


def test_snapshot_config_and_raw_node(tmp_path):
    h = FakeDriver(env=rig_with(tmp_path).env).open("FAKE0001")
    snap = tmp_path / "cam.json"
    h.snapshot_config(snap)
    assert '"ExposureTime"' in snap.read_text(encoding="utf-8")
    assert h.raw_node("DeviceModelName").value == "a2A2048-114umBAS"
    assert h.raw_node("NoSuchNode") is None


def test_unknown_serial(tmp_path):
    with pytest.raises(base.DeviceNotFound):
        FakeDriver(env=rig_with(tmp_path).env).open("NOPE")
