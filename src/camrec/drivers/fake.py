"""The fake driver: camrec's CameraDriver contract over the fake rig (`camrec.testing`).

Selected by `camrec.drivers.get_driver()` whenever `CAMREC_FAKE_RIG` is set. One fake device per
(rig, serial) lives per process, so enumerate/open/reopen see the same camera, as with a real SDK.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

import numpy as np

from camrec.core.pixels import pack, unpack
from camrec.core.pixels import spec as pixel_spec
from camrec.drivers import base
from camrec.testing.device import FakeDevice, GenericException, RuntimeException, TimeoutException
from camrec.testing.rig import ControlChannel, FakeRig

CRASH_EXIT_CODE = 70
_SELECTOR = {base.MetaField.TIMESTAMP: "Timestamp", base.MetaField.FRAME_ID: "FrameID",
             base.MetaField.EXPOSURE: "ExposureTime", base.MetaField.GAIN: "Gain",
             base.MetaField.CRC: "PayloadCRC16", base.MetaField.LINE_STATUS: "LineStatusAll",
             base.MetaField.COUNTER: "CounterValue"}

_devices: dict[tuple[str, str], FakeDevice] = {}
_devices_lock = threading.Lock()


def _device(rig: FakeRig, serial: str) -> FakeDevice:
    key = (str(rig.path.resolve()), serial)
    with _devices_lock:
        dev = _devices.get(key)
        if dev is None:
            spec = next(c for c in rig.cameras if c.serial == serial)
            control = ControlChannel(rig.control.path, from_end=True)
            dev = _devices[key] = FakeDevice(spec, rig.fault(serial), rig.clock, control=control,
                                             external_pulses=rig.external_pulses,
                                             line_toggles=rig.line_toggles.get(serial))
        return dev


class _RemovalAdapter:
    def __init__(self, callback: Callable[[], None]):
        self.callback = callback

    def OnCameraDeviceRemoved(self, owner):  # noqa: N802 - device handler protocol
        self.callback()


class FakeHandle:
    def __init__(self, device: FakeDevice, info: base.DeviceInfo):
        self.device = device
        self.info = info
        self.caps = self._read_caps()
        # Camera time is not paced by the host clock (virtual rig clock): tick-rate checks cannot run.
        self.simulated_clock = device.clock != "real"
        self._grabbing = False
        self._segment = 0
        self._settings: base.ImageSettings | None = None
        self._metadata: set[base.MetaField] = set()
        self._io = base.IoConfig()
        self._removal_adapters: list[_RemovalAdapter] = []
        self._crash_after = device.faults.crash_after_frames

    # -- capabilities
    def _node(self, name):
        return self.device.nodes.get(name)

    def _read_caps(self) -> base.Capabilities:
        n = self._node
        sel = set(self.device.chunk_selectors())
        meta = frozenset(m for m, s in _SELECTOR.items() if s in sel)
        if n("TimestampTickFrequency") is not None:
            tick = float(n("TimestampTickFrequency").Value)
        elif n("GevTimestampTickFrequency") is not None:
            tick = float(n("GevTimestampTickFrequency").Value)
        else:
            tick = 1e9 if self.info.interface == "usb3" else None
        bh = n("BinningHorizontal")
        return base.Capabilities(
            width_max=int(n("SensorWidth").Value), height_max=int(n("SensorHeight").Value),
            pixel_formats=tuple(n("PixelFormat").Symbolics),
            binning_factors=tuple(range(int(bh.Min), int(bh.Max) + 1)) if bh is not None else (1,),
            roi_increments=(int(n("Width").Inc), int(n("Height").Inc), int(n("OffsetX").Inc), int(n("OffsetY").Inc)),
            fps_max=float(n("AcquisitionFrameRate").Max),
            exposure_us_range=(float(n("ExposureTime").Min), float(n("ExposureTime").Max)),
            gain_db_range=(float(n("Gain").Min), float(n("Gain").Max)),
            lines=tuple(n("LineSelector").Symbolics) if n("LineSelector") is not None else (),
            metadata=meta, tick_hz=tick, trigger=n("TriggerMode") is not None)

    # -- configuration
    def _set(self, name, value) -> bool:
        node = self._node(name)
        if node is None or not node.IsWritable():
            return False
        try:
            node.Value = value
        except GenericException:
            return False                # out of range / not an entry: the camera keeps its value (read back)
        return True

    def apply(self, settings: base.ImageSettings) -> base.Applied:
        warnings = []
        if settings.pixel_format in self._node("PixelFormat").Symbolics:
            self._set("PixelFormat", settings.pixel_format)
        else:
            warnings.append(f"pixel format {settings.pixel_format} not supported")
        self._set("BinningSelector", "Region1")
        self._set("BinningHorizontal", int(settings.binning[0]))
        self._set("BinningVertical", int(settings.binning[1]))
        for name in ("BinningHorizontalMode", "BinningVerticalMode"):
            if settings.binning_mode in self._node(name).Symbolics:
                self._set(name, settings.binning_mode)
        self._set("OffsetX", 0)
        self._set("OffsetY", 0)
        if settings.roi is None:
            self._set("Width", self._node("Width").Max)
            self._set("Height", self._node("Height").Max)
        else:
            x, y, w, h = settings.roi
            self._set("Width", int(w))
            self._set("Height", int(h))
            self._set("OffsetX", int(x))
            self._set("OffsetY", int(y))
        if settings.exposure_us is not None:
            self._set("ExposureTime", float(settings.exposure_us))
        if settings.gain_db is not None:
            self._set("Gain", float(settings.gain_db))
        if settings.fps is not None:
            self._set("AcquisitionFrameRateEnable", True)
            self._set("AcquisitionFrameRate", float(settings.fps))
        self._settings = settings
        v = lambda name: self._node(name).Value  # noqa: E731
        values = {
            "exposure_us": float(v("ExposureTime")), "gain_db": float(v("Gain")), "fps": float(v("ResultingFrameRate")),
            "binning": (int(v("BinningHorizontal")), int(v("BinningVertical"))),
            "roi": (int(v("OffsetX")), int(v("OffsetY")), int(v("Width")), int(v("Height"))),
            "pixel_format": str(v("PixelFormat"))}
        if settings.exposure_us is not None \
                and abs(values["exposure_us"] - settings.exposure_us) > max(1.0, 0.002 * settings.exposure_us):
            warnings.append(f"exposure is {values['exposure_us']:.1f} us, not the requested "
                            f"{settings.exposure_us:.1f} us (outside the camera's range?)")
        if settings.gain_db is not None and abs(values["gain_db"] - settings.gain_db) > 0.05:
            warnings.append(f"gain is {values['gain_db']:.2f} dB, not the requested {settings.gain_db:.2f} dB")
        if settings.fps is not None and values["fps"] < settings.fps - 0.01:
            warnings.append(f"resulting frame rate {values['fps']:.3f} fps < requested {settings.fps:.3f}")
        if values["binning"] != tuple(int(b) for b in settings.binning):
            warnings.append(f"camera kept binning {values['binning'][0]}x{values['binning'][1]} "
                            f"(asked {settings.binning[0]}x{settings.binning[1]})")
        return base.Applied(values=values, warnings=warnings)

    def lock_fixed(self) -> list[str]:
        wanted = {"ExposureAuto": "Off", "GainAuto": "Off", "BalanceWhiteAuto": "Off", "LUTEnable": False,
                  "Gamma": 1.0, "BslBrightness": 0.0, "BslContrast": 0.0, "DigitalShift": 0}
        violations = []
        for name, value in wanted.items():
            node = self._node(name)
            if node is None:
                continue
            if node.IsWritable():
                node.Value = value
            if node.Value != value:
                violations.append(f"{name} = {node.Value}")
        return violations

    def configure_io(self, io: base.IoConfig) -> base.Applied:
        self._io = io
        for role, line in io.roles.items():
            self._set("LineSelector", line)
            self._set("LineMode", "Input" if role.endswith("_in") else "Output")
            if role == "exposure_out":
                self._set("LineSource", "ExposureActive")
        self._set("TriggerMode", "Off")
        if io.clock != "free-run":
            self._set("ExposureMode", "Timed")
            self._set("TriggerSelector", "FrameStart")
            self._set("TriggerActivation", "RisingEdge")
            self._set("TriggerSource", io.roles["trigger_in"])
            self._set("TriggerMode", "On")
        got = self._node("TriggerMode").Value
        if got != ("Off" if io.clock == "free-run" else "On"):
            raise base.DriverError("camera did not accept TriggerMode")
        return base.Applied({"trigger_mode": got, "trigger_source": self._node("TriggerSource").Value})

    def enable_metadata(self, want: set[base.MetaField]) -> set[base.MetaField]:
        enabled = set(want) & set(self.caps.metadata)
        self._set("ChunkModeActive", bool(enabled))
        for field, selector in _SELECTOR.items():
            if selector in self.device.chunk_selectors():
                self._set("ChunkSelector", selector)
                self._set("ChunkEnable", field in enabled)
        self._metadata = enabled
        return enabled

    # -- acquisition
    def start(self, buffers_bytes: int) -> None:
        if self.device.removed:
            raise base.DeviceLost(f"{self.info.serial} is not connected")
        self._grabbing = True
        self.device.gate.open()

    def retrieve(self, timeout_s: float) -> base.Frame | base.Timeout | base.GrabFailed:
        if not self._grabbing:
            raise base.DriverError("retrieve() before start()")
        if self._crash_after is not None and self.device.total_delivered >= self._crash_after:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(CRASH_EXIT_CODE)            # a crash: no cleanup, exactly what recovery must handle
        t0 = time.monotonic()
        try:
            raw = self.device.next_raw(int(timeout_s * 1000))
        except TimeoutException:
            return base.Timeout(time.monotonic() - t0)
        except RuntimeException as exc:
            self._grabbing = False
            raise base.DeviceLost(str(exc)) from exc
        c = raw.chunks
        fmt = str(self._node("PixelFormat").Value)
        layout = pixel_spec(fmt)
        pixels = raw.array
        if layout.dtype == np.dtype("<u2"):
            pixels = np.left_shift(pixels.astype(np.uint16), layout.significant_bits - 8)
            if layout.packed:
                pixels = unpack(pack(pixels, fmt), fmt, pixels.shape[1], pixels.shape[0])
        elif layout.channels == 3:
            pixels = np.stack((pixels, np.roll(pixels, 1, axis=1), 255 - pixels), axis=-1)
        meta = base.FrameMeta(
            frame_id=c.get("ChunkFrameID"), block_id=raw.block_id, camera_ts_ticks=raw.timestamp,
            tick_hz=self.caps.tick_hz, exposure_us=c.get("ChunkExposureTime"), gain_db=c.get("ChunkGain"),
            line_status=c.get("ChunkLineStatusAll"), trigger_counter=c.get("ChunkCounterValue"),
            crc_ok=True if "ChunkPayloadCRC16" in c else None,
            width=raw.array.shape[1], height=raw.array.shape[0], offset_x=raw.offset_x, offset_y=raw.offset_y,
            pixel_format=fmt, significant_bits=layout.significant_bits, segment=self._segment, tick_reset=raw.reset)
        return base.Frame(pixels, meta)

    def stats(self) -> base.TransportStats:
        d = self.device
        return base.TransportStats(delivered=d.delivered, failed_buffers=0, missed=0, resyncs=0,
                                   camera_dropped=d.dropped, link_errors=0)

    def stop(self) -> None:
        self._grabbing = False
        self.device.gate.close()

    def reopen(self) -> base.Applied:
        self._grabbing = False
        if self.device.removed:
            if not self.device.present():
                raise base.DeviceLost(f"{self.info.serial} is still disconnected")
            self.device.reconnect()
        self._segment += 1
        applied = self.apply(self._settings or base.ImageSettings())
        self.configure_io(self._io)
        self.enable_metadata(self._metadata)
        return applied

    @property
    def camera_buffer_frames(self) -> int:
        return self.device.camera_buffer_frames

    # -- inspection
    def snapshot_config(self, path: Path) -> None:
        values = {}
        for name, node in self.device.nodes.items():
            try:
                values[name] = node.Value
            except Exception:  # noqa: BLE001 - unreadable nodes are simply left out
                continue
        Path(path).write_text(json.dumps(values, indent=1, default=str), encoding="utf-8")

    def raw_node(self, name: str) -> base.RawNode | None:
        node = self._node(name)
        if node is None:
            return None
        def attr(a):
            try:
                return getattr(node, a)
            except Exception:  # noqa: BLE001 - not this node's kind
                return None
        return base.RawNode(name=name, value=attr("Value"), writable=node.IsWritable(),
                            entries=tuple(str(x) for x in (attr("Symbolics") or ())),
                            min=attr("Min"), max=attr("Max"), inc=attr("Inc"))

    def write_raw_node(self, name: str, value) -> base.RawNode:
        before = self.raw_node(name)
        if before is None or not before.writable:
            raise base.DriverError(f"{name}: unavailable or not writable")
        if not self._set(name, value):
            raise base.DriverError(f"{name}: camera refused {value!r}")
        after = self.raw_node(name)
        if after is None or after.value != value:
            raise base.DriverError(f"{name}: read-back did not match {value!r}")
        return after

    def on_removed(self, callback: Callable[[], None]) -> None:
        adapter = _RemovalAdapter(callback)
        self._removal_adapters.append(adapter)
        self.device.handlers.append(adapter)

    def close(self) -> None:
        self.stop()
        for a in self._removal_adapters:
            if a in self.device.handlers:
                self.device.handlers.remove(a)
        self._removal_adapters.clear()


class FakeDriver:
    name = "fake"
    route = "fake"

    def __init__(self, env: Mapping[str, str] | None = None):
        rig = FakeRig.from_env(os.environ if env is None else env)
        if rig is None:
            raise base.DriverError("the fake driver needs CAMREC_FAKE_RIG")
        self.rig = rig

    def _info(self, serial: str) -> base.DeviceInfo:
        s = next(c for c in self.rig.cameras if c.serial == serial)
        return base.DeviceInfo(vendor=s.vendor, model=s.model, serial=s.serial, interface=s.interface,
                               firmware=s.firmware, scan_type=s.scan_type, multipart=s.multipart, route=self.route,
                               sdk_version="fake")

    def devices(self) -> list[FakeDevice]:
        """The rig's fake devices (shared with fakepylon's pylon route)."""
        return [_device(self.rig, c.serial) for c in self.rig.cameras]

    def enumerate(self) -> list[base.DeviceInfo]:
        return [self._info(c.serial) for c in self.rig.cameras if _device(self.rig, c.serial).present()]

    def open(self, serial: str) -> FakeHandle:
        if serial not in {c.serial for c in self.rig.cameras}:
            raise base.DeviceNotFound(f"no camera with serial {serial!r}")
        dev = _device(self.rig, serial)
        if not dev.present():
            raise base.DeviceNotFound(f"{serial} is not connected")
        if dev.removed:
            dev.reconnect()
        return FakeHandle(dev, self._info(serial))
