"""Exercise the GenTL route without requiring a licensed producer or a camera."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import numpy as np
import pytest

from camrec.core.pixels import pack
from camrec.drivers import base
from camrec.drivers.genicam import GenTLDriver, allowed_producer


class Node:
    def __init__(self, value, *, symbols=(), low=0, high=1000, writable=True):
        self.value = value
        self.symbolics = symbols
        self.min = low
        self.max = high
        self.inc = 1
        self.writable = writable


class Buffer:
    def __init__(self, frame_id=1, fmt="Mono8"):
        self.payload = SimpleNamespace(components=[SimpleNamespace(
            data=np.arange(48, dtype=np.uint8), width=8, height=6, data_format=fmt)])
        self.timestamp = frame_id * 1000000
        self.timestamp_frequency = 1000000000
        self.module = SimpleNamespace(frame_id=frame_id)
        self.queued = 0

    def queue(self):
        self.queued += 1


class Acquirer:
    def __init__(self, generated=False):
        features = {
            "SensorWidth": Node(8), "SensorHeight": Node(6), "Width": Node(8, low=1, high=8),
            "Height": Node(6, low=1, high=6), "OffsetX": Node(0), "OffsetY": Node(0),
            "PixelFormat": Node("Mono8", symbols=("Mono8",)),
            "BinningHorizontal": Node(1, low=1, high=2), "BinningVertical": Node(1, low=1, high=2),
            "ExposureAuto": Node("Continuous"), "GainAuto": Node("Continuous"),
            "ExposureTime": Node(1000.0), "Gain": Node(0.0),
            "TimestampIncrement": Node(1),
            "AcquisitionFrameRate": Node(30.0, low=1, high=100),
            "TriggerMode": Node("Off"), "TriggerSelector": Node("FrameStart"),
            "ChunkModeActive": Node(False), "ChunkSelector": Node("Timestamp", symbols=("Timestamp", "FrameID")),
            "ChunkEnable": Node(False), "ChunkTimestamp": Node(123), "ChunkFrameID": Node(1),
        }
        self.remote_device = SimpleNamespace(node_map=SimpleNamespace(**features))
        self.data_streams = [SimpleNamespace(node_map=SimpleNamespace(
            StreamBufferHandlingMode=Node("NewestFirst", symbols=("OldestFirst", "NewestFirst")),
            StreamDroppedFrameCount=Node(0), StreamLostFrameCount=Node(0),
            StreamIncompleteFrameCount=Node(0), StreamMissedPacketCount=Node(0)))]
        self.min_num_buffers = 4
        self.num_buffers = 4
        self.started = False
        self.destroyed = False
        self.to_fetch = []
        self.generated = generated
        self.next_id = 0

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def destroy(self):
        self.destroyed = True

    def try_fetch(self, timeout):
        if self.generated and not self.to_fetch:
            time.sleep(0.01)
            self.next_id += 1
            ticks = round(self.next_id * 1e9 / 30)
            self.remote_device.node_map.ChunkTimestamp.value = ticks
            self.remote_device.node_map.ChunkFrameID.value = self.next_id
            frame = Buffer(self.next_id)
            frame.timestamp = ticks
            return frame
        return self.to_fetch.pop(0) if self.to_fetch else None


class Harvester:
    instances = []

    def __init__(self, vendor="Teledyne FLIR", generated=False):
        self.vendor = vendor
        self.generated = generated
        self.device_info_list = []
        self.acquirers = []
        self.instances.append(self)

    def update(self):
        # Real Harvester.update makes its own acquirers obsolete.
        for ia in self.acquirers:
            ia.destroy()
        self.device_info_list = [SimpleNamespace(property_dict={
            "vendor": self.vendor, "model": "BFS-U3-16S2M", "serial_number": "F1", "tl_type": "U3V"})]

    def create(self, device):
        ia = Acquirer(self.generated)
        self.acquirers.append(ia)
        return ia

    def reset(self):
        for ia in self.acquirers:
            ia.destroy()


@pytest.fixture(autouse=True)
def writable(monkeypatch):
    from genicam import genapi

    monkeypatch.setattr(genapi, "is_writable", lambda node: node.writable)


def test_vendor_filter_and_producer_scope():
    assert allowed_producer("Basler", "flir") is False
    assert allowed_producer("Teledyne FLIR", "flir") is True
    assert allowed_producer("Teledyne DALSA", "flir") is False
    assert allowed_producer("Basler", "basler") is True
    assert allowed_producer("Spinnaker", "basler") is False
    assert GenTLDriver(harvester_factory=lambda: Harvester("Basler")).enumerate() == []


def test_basler_gentl_route_selects_its_producer_and_camera(tmp_path):
    from camrec.controller import Controller
    from camrec.drivers import base as driver_base

    basler = GenTLDriver(harvester_factory=lambda: Harvester("Basler"), vendor="basler")
    flir = GenTLDriver(harvester_factory=lambda: Harvester("Teledyne FLIR"))
    assert [d.vendor for d in basler.enumerate()] == ["basler"]
    assert [d.vendor for d in flir.enumerate()] == ["flir"]
    handle = basler.open("F1")
    try:
        assert handle.info.route == "gentl"
    finally:
        handle.close()
    with pytest.raises(driver_base.DeviceNotFound):
        flir.open("missing")

    ctl = Controller(output_dir=tmp_path)
    ctl._drivers["basler:gentl"] = basler
    try:
        session = ctl.open_session("basler", route="gentl")
        cam = session.add_camera("F1", subject_id="subject1")
        assert cam.info.route == "gentl"
        assert session.driver() is basler
    finally:
        ctl.close()


def test_basler_gentl_rejects_flir_producer(tmp_path):
    wrong = tmp_path / "Spinnaker.cti"
    wrong.touch()
    with pytest.raises(base.DriverError, match="basler session requires"):
        GenTLDriver(env={"CAMREC_GENTL_CTI": str(wrong)}, harvester_factory=Harvester,
                    vendor="basler")


def test_basler_gentl_profile_round_trip_and_vendor_validation():
    from camrec.errors import ProfileError
    from camrec.settings import profiles

    data = {"session": {"vendor": "basler", "route": "gentl"}, "camera": []}
    profile = profiles.parse_profile(data)
    assert profile.session.route == "gentl"
    assert 'route = "gentl"' in profiles.to_toml(profile)
    with pytest.raises(ProfileError, match="session.route"):
        profiles.parse_profile({"session": {"vendor": "flir", "route": "pylon"}})


def test_doctor_basler_gentl_explains_missing_producer(monkeypatch, capsys):
    from argparse import Namespace

    from camrec.commands.doctor import run

    monkeypatch.delenv("CAMREC_GENTL_CTI", raising=False)
    monkeypatch.delenv("GENICAM_GENTL64_PATH", raising=False)
    assert run(Namespace(target="basler-gentl")) == 2
    out = capsys.readouterr()
    assert "camrec[gentl]" in out.out
    assert "Basler GenTL producer not found" in out.err


def test_discovery_does_not_destroy_stream_and_buffer_is_returned():
    driver = GenTLDriver(harvester_factory=Harvester)
    assert driver.enumerate()[0].serial == "F1"
    handle = driver.open("F1")
    assert handle.info.vendor == "flir" and handle.info.route == "gentl"
    assert handle.lock_fixed() == []
    applied = handle.apply(base.ImageSettings(exposure_us=1000, gain_db=0, fps=30))
    assert applied.values["pixel_format"] == "Mono8"
    assert handle.enable_metadata({base.MetaField.TIMESTAMP, base.MetaField.FRAME_ID}) == {
        base.MetaField.TIMESTAMP, base.MetaField.FRAME_ID}
    handle.start(8 * 6 * 10)
    assert handle.ia.data_streams[0].node_map.StreamBufferHandlingMode.value == "OldestFirst"
    first_ia = handle.ia
    driver.enumerate()  # refreshes a *different* Harvester
    assert first_ia.destroyed is False and first_ia.started
    raw = Buffer()
    first_ia.to_fetch.append(raw)
    frame = handle.retrieve(0.1)
    assert isinstance(frame, base.Frame)
    assert frame.meta.frame_id == 1 and frame.meta.block_id == 1
    assert frame.pixels.shape == (6, 8) and raw.queued == 0
    frame.release()
    assert raw.queued == 1
    assert handle.stats().delivered == 1
    stream = handle.ia.data_streams[0].node_map
    stream.StreamLostFrameCount.value = 2
    stream.StreamIncompleteFrameCount.value = 1
    assert handle.stats().missed == 2 and handle.stats().failed_buffers == 1
    assert isinstance(handle.retrieve(0.01), base.Timeout)
    handle.close()
    assert first_ia.destroyed


def test_rejected_payload_is_queued_and_reopen_changes_segment():
    driver = GenTLDriver(harvester_factory=Harvester)
    handle = driver.open("F1")
    handle.apply(base.ImageSettings())
    handle.start(1000)
    bad = Buffer(fmt="Mono12")
    handle.ia.to_fetch.append(bad)
    assert isinstance(handle.retrieve(0.1), base.GrabFailed)
    assert bad.queued == 1
    handle.reopen()
    assert handle.ia is not None and handle._segment == 1
    handle.start(1000)
    good = Buffer()
    handle.ia.to_fetch.append(good)
    frame = handle.retrieve(0.1)
    assert frame.meta.segment == 1
    frame.release()
    handle.close()


@pytest.mark.parametrize("fmt", ["Mono10", "Mono12", "Mono16", "Mono10p", "Mono12p",
                                  "Mono12Packed", "BayerRG8", "RGB8"])
def test_gentl_payload_formats_are_normalized_and_returned(fmt):
    class FormatHarvester(Harvester):
        def create(self, device):
            ia = super().create(device)
            ia.remote_device.node_map.PixelFormat.symbolics = ("Mono8", fmt)
            return ia

    driver = GenTLDriver(harvester_factory=FormatHarvester)
    handle = driver.open("F1")
    assert fmt in handle.caps.pixel_formats
    assert handle.apply(base.ImageSettings(pixel_format=fmt)).values["pixel_format"] == fmt
    handle.start(2000)
    raw = Buffer(fmt=fmt)
    values = (np.arange(48, dtype=np.uint16).reshape(6, 8) * 7)
    if fmt == "RGB8":
        expected = np.stack((values, values + 1, values + 2), axis=-1).astype(np.uint8)
    elif fmt.startswith("Bayer"):
        expected = values.astype(np.uint8)
    else:
        expected = values
    raw.payload.components[0].data = (np.frombuffer(pack(expected, fmt), dtype=np.uint8)
                                      if fmt.endswith(("p", "Packed")) else expected.reshape(-1))
    handle.ia.to_fetch.append(raw)
    frame = handle.retrieve(0.1)
    assert isinstance(frame, base.Frame)
    assert frame.meta.pixel_format == fmt and frame.pixels.shape == expected.shape
    np.testing.assert_array_equal(frame.pixels, expected)
    assert raw.queued == 0
    frame.release()
    assert raw.queued == 1
    handle.close()


def test_producer_timestamp_is_not_assumed_to_be_camera_time():
    driver = GenTLDriver(harvester_factory=Harvester)
    handle = driver.open("F1")
    del handle.ia.remote_device.node_map.ChunkSelector
    assert handle.enable_metadata({base.MetaField.TIMESTAMP}) == set()
    handle.apply(base.ImageSettings())
    handle.start(1000)
    raw = Buffer()
    handle.ia.to_fetch.append(raw)
    frame = handle.retrieve(0.1)
    assert frame.meta.camera_ts_ticks is None
    frame.release()
    handle.close()


@pytest.mark.parametrize("vendor,producer_vendor", [("flir", "Teledyne FLIR"), ("basler", "Basler")])
def test_gentl_route_reaches_verified_recording(tmp_path, vendor, producer_vendor):
    from camrec.controller import Controller

    driver = GenTLDriver(harvester_factory=lambda: Harvester(producer_vendor, generated=True), vendor=vendor)
    ctl = Controller(output_dir=tmp_path / "out")
    ctl._drivers["flir" if vendor == "flir" else "basler:gentl"] = driver
    try:
        cam = ctl.open_session(vendor, route="gentl").add_camera("F1", subject_id="subject1")
        cam.configure(duration="00:00:01", codec="FFV1")
        cam.start()
        result = cam.wait_finished(timeout=120)
        assert result.summary["camera"]["vendor"] == vendor
        assert json.loads((result.path / "session.json").read_text())["camera"]["route"] == "gentl"
        assert result.summary["joined"]["verified"]
        assert result.summary["frames"]["recorded"] == 30
    finally:
        ctl.close()
