"""The Basler driver over fakepylon (Phase 1 Task 7): golden v5.4 equivalence through the whole recorder, pylon
buffer hand-back, the refusal when fixed settings do not stick, and driver selection."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from camrec.controller import Controller
from camrec.core.pixels import pack
from camrec.drivers import FAKE_ROUTE_VAR, base, get_driver
from camrec.drivers.basler import BaslerDriver, BaslerHandle
from camrec.drivers.fake import FakeDriver
from camrec.errors import CamrecError
from camrec.testing import FakeCameraSpec, FakeRig, fakepylon
from camrec.testing.fakepylon import pylon as fake_pylon
from camrec.testing.legacy import golden
from camrec.testing.specs import FaultPlan

GOLDEN = Path(__file__).resolve().parents[1] / "golden" / "v54_ffv1_32x24_30f.json"


@pytest.mark.parametrize("fmt", ["Mono12p", "Mono12Packed", "Mono10p"])
def test_pylon_packed_payload_decodes_and_releases_result(fmt):
    values = np.arange(8, dtype=np.uint16).reshape(2, 4) * 13
    wire = np.frombuffer(pack(values, fmt), dtype=np.uint8)
    released = []

    @contextmanager
    def zero_copy(*, raw):
        assert raw is True
        yield wire

    result = SimpleNamespace(Width=4, Height=2, TimeStamp=1, BlockID=1,
                             GetArrayZeroCopy=zero_copy, Release=lambda: released.append(True))
    handle = object.__new__(BaslerHandle)
    handle.n = SimpleNamespace(value=lambda name, default=None: fmt if name == "PixelFormat" else default)
    handle.info = SimpleNamespace(serial="test")
    handle.caps = SimpleNamespace(tick_hz=1e9)
    handle._metadata = set()
    handle._segment = 0
    handle._delivered = 0
    handle._last_ts = None
    frame = handle._frame(result)
    np.testing.assert_array_equal(frame.pixels, values)
    assert frame.meta.pixel_format == fmt
    assert released == [True]
    frame.release()
    assert released == [True]


def _rig(tmp_path, cameras=None, **kw) -> FakeRig:
    return FakeRig(cameras=cameras or [dataclass_copy(c) for c in golden.GOLDEN_RIG.cameras],
                   workdir=tmp_path / "rig", **kw)


def dataclass_copy(spec: FakeCameraSpec) -> FakeCameraSpec:
    return FakeCameraSpec(**spec.to_dict())


def _record(rig: FakeRig, out: Path, seconds: float, codec: str = "FFV1"):
    ctl = Controller(output_dir=out, env={**rig.env, FAKE_ROUTE_VAR: "pylon"})
    try:
        assert isinstance(ctl.driver("basler"), BaslerDriver)
        cam = ctl.open_session(vendor="basler").add_camera(rig.cameras[0].serial, subject_id="m1")
        cam.configure(duration=f"00:00:{int(seconds):02d}", codec=codec)
        cam.start()
        return cam.wait_finished(timeout=300)
    finally:
        ctl.close()


def test_driver_selection(tmp_path):
    rig = _rig(tmp_path)
    assert isinstance(get_driver("basler", rig.env), FakeDriver)
    assert isinstance(get_driver("basler", {**rig.env, FAKE_ROUTE_VAR: "pylon"}), BaslerDriver)
    assert isinstance(get_driver("flir", {**rig.env, FAKE_ROUTE_VAR: "pylon"}), FakeDriver)
    with pytest.raises(base.DriverError, match="Spinnaker GenTL"):
        get_driver("flir", {})


def test_golden_equivalence_through_the_basler_driver(tmp_path):
    """v5.4 golden run (fakepylon) == camrec recorder + Basler driver over fakepylon: identical frame ids, block ids,
    camera timestamps, RAW MD5s, FFV1 decoded MD5s, exposure and gain (plan §12.1)."""
    frozen = json.loads(GOLDEN.read_text(encoding="utf-8"))
    res = _record(_rig(tmp_path), tmp_path / "out", golden.GOLDEN_SECONDS, golden.GOLDEN_CODEC)
    assert res.stop_reason == "duration_reached" and res.summary["joined"]["verified"]
    rows = golden.metadata_rows(res.path)
    assert len(rows) == len(frozen["rows"])
    for col in ("frame_id", "block_id", "camera_timestamp_ticks", "md5", "decoded_md5", "exposure_us", "gain_db",
                "width", "height", "segment"):
        assert [r[col] for r in rows] == [r[col] for r in frozen["rows"]], col
    cfg = json.loads((res.path / "camera_config.json").read_text(encoding="utf-8"))
    assert cfg["route"] == "pylon" and cfg["nodes"]["PixelFormat"] == "Mono8"


def test_drops_are_counted_by_cause_over_pylon(tmp_path):
    spec = dataclass_copy(golden.GOLDEN_RIG.cameras[0])
    rig = _rig(tmp_path, cameras=[spec], faults={spec.serial: FaultPlan(drop_frame_ids=[10, 11, 40])})
    res = _record(rig, tmp_path / "out", 2)
    f = res.summary["frames"]
    assert f["missing"] == 3 and f["lost_by_cause"]["camera"] == 3
    assert res.summary["joined"]["verified"]


def test_every_pylon_buffer_is_handed_back(tmp_path, monkeypatch):
    released, created = [], []
    orig_init, orig_release = fake_pylon.GrabResult.__init__, fake_pylon.GrabResult.Release

    def init(self, *a, **kw):
        orig_init(self, *a, **kw)
        created.append(self)

    def release(self):
        released.append(self)
        orig_release(self)

    monkeypatch.setattr(fake_pylon.GrabResult, "__init__", init)
    monkeypatch.setattr(fake_pylon.GrabResult, "Release", release)
    rig = _rig(tmp_path)
    drv = BaslerDriver(pylon=fakepylon.bound(FakeDriver(env=rig.env).devices))
    h = drv.open("FAKE0001")
    try:
        h.apply(base.ImageSettings())
        h.start(1 << 20)
        for _ in range(5):
            f = h.retrieve(2.0)
            assert isinstance(f, base.Frame)
            assert created[-1] not in released, "held while the backend reads the pixels"
            f.release()
            assert created[-1] in released, "handed back to pylon on release()"
        assert len(released) == len(created) == 5
    finally:
        h.close()


def test_recording_refused_when_fixed_settings_do_not_stick(tmp_path):
    """v5.4: a recording with silently changing brightness is worse than none."""
    spec = dataclass_copy(golden.GOLDEN_RIG.cameras[0])
    spec = FakeCameraSpec(**{**spec.to_dict(), "nodes": {"Gamma": 0.7}})
    rig = _rig(tmp_path, cameras=[spec])
    drv = BaslerDriver(pylon=fakepylon.bound(FakeDriver(env=rig.env).devices))
    h = drv.open(spec.serial)
    h.n.get("Gamma")._writable = False             # a camera that will not let go of its gamma
    assert h.lock_fixed() == ["Gamma = 0.7"]
    h.close()


def test_controller_refuses_unfixable_camera(tmp_path, monkeypatch):
    rig = _rig(tmp_path)
    monkeypatch.setattr("camrec.drivers.basler.BaslerHandle.lock_fixed", lambda self: ["LUTEnable = True"])
    ctl = Controller(output_dir=tmp_path / "out", env={**rig.env, FAKE_ROUTE_VAR: "pylon"})
    try:
        cam = ctl.open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
        cam.configure(duration="00:00:01", codec="FFV1")
        with pytest.raises(CamrecError, match="did not accept fixed settings"):
            cam.start()
        assert not (tmp_path / "out").exists(), "nothing is created for a refused camera"
    finally:
        ctl.close()


def test_missing_pypylon_is_a_driver_error(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "pypylon", None)
    with pytest.raises(base.DriverError, match="pypylon is not installed"):
        BaslerDriver()
