"""fakepylon: the pypylon surface v5.4 uses, without hardware (Phase 1 Task 2)."""
import hashlib
import sys

import pytest

from camrec.testing import FakeCameraSpec, FaultPlan, fakepylon


def spec(**kw):
    base = dict(serial="FAKE0001", vendor="basler", model="a2A2048-114umBAS", width=32, height=24,
                fps=30.0, pixel_format="Mono8", tick_hz=1e9)
    base.update(kw)
    return FakeCameraSpec(**base)


@pytest.fixture
def pylon():
    with fakepylon.installed([spec()]) as mod:
        yield mod


def open_cam(pylon, gate_open=True):
    tl = pylon.TlFactory.GetInstance()
    (dev,) = tl.EnumerateDevices()
    cam = pylon.InstantCamera(tl.CreateDevice(dev))
    cam.Open()
    if gate_open:
        cam.fake.gate.open()
    return cam


def test_installed_replaces_and_restores_pypylon():
    before = sys.modules.get("pypylon")
    with fakepylon.installed([spec()]):
        from pypylon import pylon as p
        assert p.__name__.startswith("camrec.testing.fakepylon")
    assert sys.modules.get("pypylon") is before


def test_enumeration(pylon):
    (dev,) = pylon.TlFactory.GetInstance().EnumerateDevices()
    assert dev.GetSerialNumber() == "FAKE0001"
    assert dev.GetModelName() == "a2A2048-114umBAS"
    assert dev.GetDeviceClass() == "BaslerUsb"
    assert dev.GetVendorName() == "Basler"


def test_nodes_get_set_and_validate(pylon):
    cam = open_cam(pylon)
    cam.ExposureTime.Value = 5000.0
    assert cam.ExposureTime.Value == 5000.0
    assert "Off" in [str(s) for s in cam.ExposureAuto.Symbolics]
    with pytest.raises(pylon.InvalidArgumentException):
        cam.ExposureAuto.Value = "Sometimes"
    assert cam.Width.Max == 32 and cam.Height.Max == 24
    cam.BinningHorizontal.Value = 2
    assert cam.Width.Max == 16


def test_missing_node_is_placeholder_like_pypylon_26_6(pylon):
    cam = open_cam(pylon)
    n = cam.NoSuchNode
    assert n.IsValid() is False and n.IsReadable() is False and n.IsWritable() is False
    with pytest.raises(pylon.LogicalErrorException):
        _ = n.Value


def test_legacy_mode_raises_attribute_error():
    with fakepylon.installed([spec()], placeholder_nodes=False) as p:
        cam = open_cam(p)
        with pytest.raises(AttributeError):
            _ = cam.NoSuchNode


def _grab(pylon, cam, n):
    out = []
    for _ in range(n):
        res = cam.RetrieveResult(1000, pylon.TimeoutHandling_ThrowException)
        assert res.IsValid() and res.GrabSucceeded()
        with res.GetArrayZeroCopy() as arr:
            out.append((int(res.ChunkFrameID.Value), int(res.BlockID), int(res.ChunkTimestamp.Value),
                        hashlib.md5(arr.tobytes()).hexdigest(), arr.shape))
        res.Release()
    return out


def enable_chunks(cam):
    cam.ChunkModeActive.Value = True
    for sel in ("Timestamp", "FrameID", "ExposureTime", "Gain", "PayloadCRC16"):
        cam.ChunkSelector.Value = sel
        cam.ChunkEnable.Value = True


def test_frames_and_chunks(pylon):
    cam = open_cam(pylon)
    enable_chunks(cam)
    cam.StartGrabbing(pylon.GrabStrategy_OneByOne)
    frames = _grab(pylon, cam, 5)
    assert [f[0] for f in frames] == [0, 1, 2, 3, 4]
    assert [f[1] for f in frames] == [0, 1, 2, 3, 4]
    t0 = frames[0][2]
    assert [f[2] - t0 for f in frames] == [round(i * 1e9 / 30.0) for i in range(5)], "exact times, rounded once"
    assert frames[0][4] == (24, 32)
    assert len({f[3] for f in frames}) == 5, "frames differ"


def test_frames_are_deterministic():
    def run():
        with fakepylon.installed([spec()]) as p:
            cam = open_cam(p)
            enable_chunks(cam)
            cam.StartGrabbing(p.GrabStrategy_OneByOne)
            return _grab(p, cam, 4)
    assert run() == run()


def test_chunks_absent_until_enabled(pylon):
    cam = open_cam(pylon)
    cam.StartGrabbing(pylon.GrabStrategy_OneByOne)
    res = cam.RetrieveResult(1000, pylon.TimeoutHandling_ThrowException)
    with pytest.raises(AttributeError):          # real pypylon: "no attribute 'ChunkFrameID' in GrabResult"
        _ = res.ChunkFrameID.Value
    assert res.TimeStamp >= 0


def test_gate_closed_times_out_then_delivers_exact_count(pylon):
    cam = open_cam(pylon, gate_open=False)
    cam.StartGrabbing(pylon.GrabStrategy_OneByOne)
    with pytest.raises(pylon.TimeoutException):
        cam.RetrieveResult(50, pylon.TimeoutHandling_ThrowException)
    cam.fake.gate.open(3)
    enable_chunks(cam)
    assert len(_grab(pylon, cam, 3)) == 3
    with pytest.raises(pylon.TimeoutException):
        cam.RetrieveResult(50, pylon.TimeoutHandling_ThrowException)
    assert cam.fake.delivered == 3


def test_dropped_frames_skip_frame_id_not_block_id():
    with fakepylon.installed([spec()], faults={"FAKE0001": FaultPlan(drop_frame_ids=[2, 3])}) as p:
        cam = open_cam(p)
        enable_chunks(cam)
        cam.StartGrabbing(p.GrabStrategy_OneByOne)
        frames = _grab(p, cam, 4)
    assert [f[0] for f in frames] == [0, 1, 4, 5]
    assert [f[1] for f in frames] == [0, 1, 2, 3], "camera-internal drop: BlockID stays continuous"


def test_clock_ppm_scales_ticks():
    with fakepylon.installed([spec(clock_ppm=100.0)]) as p:
        cam = open_cam(p)
        enable_chunks(cam)
        cam.StartGrabbing(p.GrabStrategy_OneByOne)
        f = _grab(p, cam, 2)
    assert f[1][2] - f[0][2] == round(1e9 / (30.0 * (1 + 100e-6)))


def test_stream_statistics_node_map(pylon):
    cam = open_cam(pylon)
    sg = cam.GetStreamGrabberNodeMap()
    assert sg.GetNode("Statistic_Missed_Frame_Count").GetValue() == 0
    assert sg.GetNode("Statistic_Failed_Buffer_Count").GetValue() == 0


def test_removal_handler_and_lifecycle(pylon):
    tl = pylon.TlFactory.GetInstance()
    cam = pylon.InstantCamera(tl.CreateDevice(tl.EnumerateDevices()[0]))

    class H(pylon.ConfigurationEventHandler):
        removed = False

        def OnCameraDeviceRemoved(self, camera):
            H.removed = True

    cam.RegisterConfiguration(H(), pylon.RegistrationMode_Append, pylon.Cleanup_None)
    cam.Open()
    assert cam.IsOpen()
    cam.fake.remove()
    assert H.removed and cam.IsCameraDeviceRemoved()
    cam.Close()
    cam.DestroyDevice()
