"""Driver conformance suite (plan §5.2): every driver honours the CameraHandle contract the same way.

Targets:
- `fake`             the fake driver over a fake rig;
- `basler-fakepylon` the Basler driver over fakepylon, on the same fake devices (faults, disconnects);
- `basler-emulator`  the Basler driver over real pypylon and pylon's camera emulator (skipped without pypylon);
- `piopsin`          the PiOpsin driver over the network protocol, to a simulated camera (skipped without piopsin);
- `basler-hardware`  a real Basler camera; opt-in with CAMREC_TEST_HARDWARE=1 (it changes camera settings).

Checks: release timing, segment increments on reopen, unsupported fields are None, capability detection with
PlaceholderParameter nodes, read-back of applied settings, removal callback and reconnect.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any

import pytest

from camrec.drivers import base
from camrec.drivers.fake import FakeDriver
from camrec.testing import FakeCameraSpec, FakeRig, fakepylon

TARGETS = ["fake", "basler-fakepylon", "basler-emulator", "piopsin", "basler-hardware"]
FAKE_TARGETS = ("fake", "basler-fakepylon")
META_ATTR = {base.MetaField.FRAME_ID: "frame_id", base.MetaField.EXPOSURE: "exposure_us",
             base.MetaField.GAIN: "gain_db", base.MetaField.CRC: "crc_ok",
             base.MetaField.LINE_STATUS: "line_status", base.MetaField.COUNTER: "trigger_counter"}


@dataclass
class Target:
    name: str
    driver: base.CameraDriver
    serial: str
    rig: FakeRig | None = None
    vendor: str = "basler"
    cleanup: list[Any] = field(default_factory=list)
    handles: list[Any] = field(default_factory=list)

    @property
    def fake(self) -> bool:
        return self.rig is not None

    def open(self):
        h = self.driver.open(self.serial)
        self.handles.append(h)
        return h


def _spec(**kw) -> FakeCameraSpec:
    base_kw = dict(serial="FAKE0001", vendor="basler", model="a2A2048-114umBAS", width=64, height=48, fps=30.0,
                   pixel_format="Mono8", tick_hz=1e9)
    base_kw.update(kw)
    return FakeCameraSpec(**base_kw)


def _pylon_or_skip():
    try:
        from pypylon import pylon  # noqa: F401
    except ImportError:
        pytest.skip("pypylon is not installed")
    from camrec.drivers.basler import BaslerDriver
    return BaslerDriver()


@pytest.fixture
def make_target(request, tmp_path):
    made: list[Target] = []

    def _make(name: str, **spec_kw) -> Target:
        if name in FAKE_TARGETS:
            rig = FakeRig(cameras=[_spec(**spec_kw)], workdir=tmp_path / f"rig{len(made)}")
            fake = FakeDriver(env=rig.env)
            if name == "fake":
                drv = fake
            else:
                from camrec.drivers.basler import BaslerDriver
                drv = BaslerDriver(pylon=fakepylon.bound(fake.devices))
            t = Target(name, drv, "FAKE0001", rig=rig)
        elif name == "piopsin":
            pytest.importorskip("piopsin")
            from piopsin.server.service import CameraService, Config
            from piopsin.sim import SimSource

            from camrec.drivers.piopsin import PiopsinDriver
            service = CameraService(SimSource(serial="51CC0001", width=128, height=96),
                                    Config(host="127.0.0.1", port=0, discovery=False))
            service.start()
            drv = PiopsinDriver(env={"CAMREC_PIOPSIN_HOSTS": f"127.0.0.1:{service.port}"})
            t = Target(name, drv, "51CC0001", vendor="piopsin", cleanup=[service.close])
        elif name == "basler-emulator":
            if spec_kw:
                pytest.skip("the pylon emulator cannot be reshaped")
            os.environ.setdefault("PYLON_CAMEMU", "1")
            drv = _pylon_or_skip()
            emu = [d for d in drv.enumerate() if d.interface == "emulated"]
            if not emu:
                pytest.skip("no pylon camera emulator device (PYLON_CAMEMU must be set before pylon starts)")
            t = Target(name, drv, emu[0].serial)
        else:
            if os.environ.get("CAMREC_TEST_HARDWARE") != "1":
                pytest.skip("hardware conformance is opt-in: CAMREC_TEST_HARDWARE=1")
            if spec_kw:
                pytest.skip("a real camera cannot be reshaped")
            drv = _pylon_or_skip()
            real = [d for d in drv.enumerate() if d.interface != "emulated"]
            if not real:
                pytest.skip("no Basler camera attached")
            t = Target(name, drv, real[0].serial)
        made.append(t)
        return t

    yield _make
    for t in made:
        for h in t.handles:
            try:
                h.close()
            except Exception:  # noqa: BLE001
                pass
        for f in t.cleanup:
            f()


@pytest.fixture(params=TARGETS)
def target(request, make_target) -> Target:
    return make_target(request.param)


def _small(h) -> base.ImageSettings:
    return base.ImageSettings(roi=(0, 0, min(64, h.caps.width_max), min(48, h.caps.height_max)))


def _frame(h, timeout_s: float = 5.0) -> base.Frame:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        res = h.retrieve(1.0)
        if isinstance(res, base.Frame):
            return res
        assert isinstance(res, base.Timeout), res
    raise AssertionError("no frame")


# ---------------------------------------------------------------- enumeration and capabilities

def test_enumerate_and_open(target):
    infos = {d.serial: d for d in target.driver.enumerate()}
    assert target.serial in infos
    info = infos[target.serial]
    assert info.vendor == target.vendor and info.route == target.driver.route
    with pytest.raises(base.DeviceNotFound):
        target.driver.open("NO-SUCH-SERIAL")
    h = target.open()
    assert isinstance(h, base.CameraHandle)
    assert h.info.serial == target.serial


def test_capabilities_read_from_device(target):
    caps = target.open().caps
    assert caps.width_max > 0 and caps.height_max > 0
    assert "Mono8" in caps.pixel_formats
    assert 1 in caps.binning_factors
    assert all(i >= 1 for i in caps.roi_increments)
    assert caps.metadata <= frozenset(base.MetaField)
    for rng in (caps.exposure_us_range, caps.gain_db_range):
        assert rng is None or rng[0] <= rng[1]


@pytest.mark.parametrize("name", FAKE_TARGETS)
def test_capability_detection_with_placeholder_nodes(make_target, name):
    """Missing nodes come back as PlaceholderParameter over pylon: a node that is not there is not a feature."""
    t = make_target(name, nodes={"BinningHorizontal": None, "BinningVertical": None, "TriggerMode": None,
                                 "LineSelector": None,
                                 "ChunkSelector": ["Timestamp", "FrameID"]})
    caps = t.open().caps
    assert caps.binning_factors == (1,)
    assert caps.trigger is False
    assert caps.lines == ()
    assert caps.metadata == {base.MetaField.TIMESTAMP, base.MetaField.FRAME_ID}


# ---------------------------------------------------------------- settings

def test_applied_settings_are_read_back(target):
    h = target.open()
    assert h.lock_fixed() == []
    lo, hi = h.caps.exposure_us_range
    exposure = min(max(lo, 2000.0), hi)
    s = _small(h)
    s.exposure_us = exposure
    if h.caps.gain_db_range is not None:
        s.gain_db = h.caps.gain_db_range[0]
    applied = h.apply(s)
    v = applied.values
    assert v["exposure_us"] == pytest.approx(h.raw_node("ExposureTime").value)
    assert v["exposure_us"] == pytest.approx(exposure, rel=0.01, abs=1.0)
    assert v["roi"] == (0, 0, s.roi[2], s.roi[3])
    assert v["pixel_format"] == "Mono8"
    assert v["binning"] == (1, 1)
    assert applied.warnings == []


def test_out_of_range_value_reports_what_the_camera_holds(target):
    h = target.open()
    lo, hi = h.caps.exposure_us_range
    s = _small(h)
    s.exposure_us = hi * 10
    applied = h.apply(s)
    held = h.raw_node("ExposureTime").value
    assert applied.values["exposure_us"] == pytest.approx(held), "never echoed: read back"
    assert held <= hi
    assert any("exposure" in w for w in applied.warnings)


def test_raw_node_and_snapshot(target, tmp_path):
    h = target.open()
    assert h.raw_node("NoSuchNodeAnywhere") is None
    node = h.raw_node("Width")
    assert node is not None and node.value > 0
    h.snapshot_config(tmp_path / "camera_config.json")
    assert (tmp_path / "camera_config.json").stat().st_size > 0


# ---------------------------------------------------------------- frames

def test_release_semantics(target):
    h = target.open()
    h.apply(_small(h))
    h.enable_metadata(set(base.MetaField))
    h.start(16 * 1024 * 1024)
    try:
        frames = [_frame(h) for _ in range(3)]
        for f in frames:
            assert f.pixels.shape == (f.meta.height, f.meta.width)
            f.release()
            assert f.released
            with pytest.raises(base.ReleasedFrameError):
                _ = f.pixels
            f.release()                                 # idempotent
        for _ in range(60):                             # more frames than any buffer pool: buffers come back
            _frame(h).release()
        st = h.stats()
        assert st.delivered >= 63
        for name in ("failed_buffers", "missed", "resyncs", "camera_dropped", "link_errors"):
            v = getattr(st, name)
            assert v is None or (isinstance(v, int) and v >= 0), name
    finally:
        h.stop()


def test_unsupported_fields_are_none(target):
    h = target.open()
    h.apply(_small(h))
    enabled = h.enable_metadata(set(base.MetaField))
    assert enabled <= h.caps.metadata
    h.start(16 * 1024 * 1024)
    try:
        f = _frame(h)
        m = f.meta
        f.release()
    finally:
        h.stop()
    for fld, attr in META_ATTR.items():
        if fld not in enabled:
            assert getattr(m, attr) is None, f"{attr} must be None when {fld.value} is not supported/enabled"
    if base.MetaField.FRAME_ID in enabled:
        assert isinstance(m.frame_id, int)
    assert m.segment == 0 and m.tick_reset is False
    assert m.pixel_format == "Mono8" and m.significant_bits == 8
    assert m.host_ns_at_retrieve is None, "filled by the backend, never by the driver"


@pytest.mark.parametrize("name", FAKE_TARGETS)
def test_disabled_chunks_give_none(make_target, name):
    t = make_target(name, nodes={"ChunkSelector": ["Timestamp"]})
    h = t.open()
    h.apply(_small(h))
    assert h.enable_metadata(set(base.MetaField)) == {base.MetaField.TIMESTAMP}
    h.start(16 * 1024 * 1024)
    try:
        f = _frame(h)
        m = f.meta
        f.release()
    finally:
        h.stop()
    assert m.camera_ts_ticks is not None
    assert (m.frame_id, m.exposure_us, m.gain_db, m.crc_ok, m.line_status, m.trigger_counter) == (None,) * 6


def test_segment_increments_on_reopen(target):
    h = target.open()
    h.apply(_small(h))
    want = h.enable_metadata(set(base.MetaField))
    h.start(16 * 1024 * 1024)
    f = _frame(h)
    assert f.meta.segment == 0
    f.release()
    h.stop()
    applied = h.reopen()
    assert applied.values["roi"][2:] == (min(64, h.caps.width_max), min(48, h.caps.height_max)), \
        "reopen re-applies the last settings"
    assert h.enable_metadata(want) == want
    h.start(16 * 1024 * 1024)
    try:
        f = _frame(h)
        assert f.meta.segment == 1
        assert f.meta.tick_reset is False, "a plain reopen does not restart the camera's clock"
        f.release()
    finally:
        h.stop()


@pytest.mark.parametrize("name", FAKE_TARGETS)
def test_disconnect_callback_and_reconnect(make_target, name):
    t = make_target(name)
    h = t.open()
    removed = []
    h.on_removed(lambda: removed.append(True))
    h.apply(_small(h))
    h.enable_metadata(set(base.MetaField))
    h.start(16 * 1024 * 1024)
    f = _frame(h)
    last_ts = f.meta.camera_ts_ticks
    f.release()
    t.rig.inject("FAKE0001", "disconnect", for_s=0.3)
    with pytest.raises(base.DeviceLost):
        for _ in range(20):
            res = h.retrieve(0.5)
            if isinstance(res, base.Frame):
                res.release()
    assert removed, "on_removed callback fired"
    h.stop()
    with pytest.raises(base.DeviceLost):
        h.reopen()                                  # still unplugged
    time.sleep(0.4)
    h.reopen()
    h.start(16 * 1024 * 1024)
    try:
        f = _frame(h)
        assert f.meta.segment == 1, "a successful reopen starts a segment (the failed attempt does not)"
        assert f.meta.tick_reset is True and f.meta.camera_ts_ticks < last_ts
        f.release()
    finally:
        h.stop()
