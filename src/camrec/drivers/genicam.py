"""Basler and FLIR USB3/GigE cameras through their own GenTL producers and Harvesters.

The FLIR producer is installed with Spinnaker. A session loads only its vendor's
producer. Unsupported fields stay unknown, rather than being inferred.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import numpy as np

from camrec.core.log import log
from camrec.core.pixels import FORMATS, unpack
from camrec.core.pixels import spec as pixel_spec
from camrec.drivers import base

_CHUNKS = {
    base.MetaField.TIMESTAMP: ("Timestamp", "TimeStamp"),
    base.MetaField.FRAME_ID: ("FrameID", "FrameId"),
    base.MetaField.EXPOSURE: ("ExposureTime", "ExposureTimeAbs"),
    base.MetaField.GAIN: ("Gain",),
    base.MetaField.LINE_STATUS: ("LineStatusAll",),
    base.MetaField.COUNTER: ("CounterValue",),
}
_CHUNK_VALUES = {
    base.MetaField.TIMESTAMP: ("ChunkTimestamp", "ChunkTimeStamp"),
    base.MetaField.FRAME_ID: ("ChunkFrameID", "ChunkFrameId"),
    base.MetaField.EXPOSURE: ("ChunkExposureTime", "ChunkExposureTimeAbs"),
    base.MetaField.GAIN: ("ChunkGain",),
    base.MetaField.LINE_STATUS: ("ChunkLineStatusAll",),
    base.MetaField.COUNTER: ("ChunkCounterValue",),
}
_SNAPSHOT = ("DeviceVendorName", "DeviceModelName", "DeviceSerialNumber", "DeviceFirmwareVersion",
             "SensorWidth", "SensorHeight", "Width", "Height", "OffsetX", "OffsetY", "PixelFormat",
             "BinningHorizontal", "BinningVertical", "ExposureAuto", "ExposureTime", "ExposureTimeAbs",
             "GainAuto", "Gain", "AcquisitionMode", "AcquisitionFrameRate", "AcquisitionFrameRateAbs",
             "TriggerSelector", "TriggerMode", "TriggerSource", "ChunkModeActive", "GammaEnable", "Gamma")
_INTERFACE = {"U3V": "usb3", "USB3": "usb3", "GEV": "gige", "GIGE": "gige"}


def allowed_producer(producer: str, camera_vendor: str = "flir") -> bool:
    """Reject a producer from another maker, even when it can see the camera."""
    name = producer.casefold()
    if camera_vendor.casefold() == "flir":
        return any(token in name for token in ("flir", "spinnaker", "point grey"))
    if camera_vendor.casefold() == "basler":
        return "basler" in name
    return camera_vendor.casefold() in name


def _is_flir_vendor(vendor: str) -> bool:
    name = vendor.casefold()
    return "flir" in name or "point grey" in name


def _matches_vendor(vendor: str, expected: str) -> bool:
    if expected == "flir":
        return _is_flir_vendor(vendor)
    return expected.casefold() in vendor.casefold()


def _cti_paths(env: Mapping[str, str], vendor: str = "flir") -> list[Path]:
    explicit = env.get("CAMREC_GENTL_CTI", "").strip()
    if explicit:
        return [Path(explicit)]
    result: list[Path] = []
    for folder in env.get("GENICAM_GENTL64_PATH", "").split(os.pathsep):
        if folder:
            result.extend(p for p in Path(folder).glob("*.cti") if allowed_producer(p.name, vendor))
    return result


def _safe(fn: Callable[[], Any], default=None):
    try:
        return fn()
    except Exception:  # noqa: BLE001 - optional GenApi nodes differ by model
        return default


class _Nodes:
    def __init__(self, node_map):
        self.node_map = node_map

    def get(self, name: str):
        return _safe(lambda: getattr(self.node_map, name))

    def value(self, name: str, default=None):
        node = self.get(name)
        return _safe(lambda: node.value, default) if node is not None else default

    def writable(self, name: str) -> bool:
        node = self.get(name)
        if node is None:
            return False
        from genicam import genapi

        return node is not None and bool(_safe(lambda: genapi.is_writable(node), False))

    def set(self, name: str, value: Any) -> bool:
        node = self.get(name)
        if node is None or not self.writable(name):
            return False
        try:
            node.value = value
            return True
        except Exception:  # noqa: BLE001
            return False

    def entries(self, name: str) -> tuple[str, ...]:
        node = self.get(name)
        symbols = _safe(lambda: node.symbolics)
        return tuple(map(str, symbols)) if symbols is not None else ()

    def bounds(self, name: str) -> tuple[float, float] | None:
        node = self.get(name)
        return _safe(lambda: (float(node.min), float(node.max))) if node is not None else None

    def inc(self, name: str) -> int:
        node = self.get(name)
        return int(_safe(lambda: node.inc, 1) or 1)


def _first(n: _Nodes, *names: str):
    return next((n.value(name) for name in names if n.value(name) is not None), None)


class GenTLHandle:
    def __init__(self, driver: GenTLDriver, info: base.DeviceInfo):
        self.driver = driver
        self.info = info
        self.harvester, self.ia = driver.make_acquirer(info.serial)
        self.n = _Nodes(self.ia.remote_device.node_map)
        try:
            self.caps = self._caps()
        except Exception:
            _safe(self.ia.destroy)
            _safe(self.harvester.reset)
            raise
        self._settings = base.ImageSettings()
        self._io = base.IoConfig()
        self._metadata: set[base.MetaField] = set()
        self._callbacks: list[Callable[[], None]] = []
        self._segment = 0
        self._last_ts: int | None = None
        self._delivered = 0
        self._started = False
        self._buffers_bytes = 0
        self._stream_base: dict[str, int | None] = {}

    def _stream_nodes(self) -> _Nodes | None:
        streams = _safe(lambda: self.ia.data_streams, [])
        node_map = _safe(lambda: streams[0].node_map) if streams else None
        return _Nodes(node_map) if node_map is not None else None

    def _stream_counters(self) -> dict[str, int | None]:
        n = self._stream_nodes()
        names = ("StreamDroppedFrameCount", "StreamLostFrameCount", "StreamIncompleteFrameCount",
                 "StreamMissedPacketCount")
        return {key: _safe(lambda key=key: int(n.value(key))) if n is not None else None for key in names}

    def _caps(self) -> base.Capabilities:
        n = self.n
        width = _first(n, "SensorWidth", "WidthMax", "Width")
        height = _first(n, "SensorHeight", "HeightMax", "Height")
        if width is None or height is None:
            raise base.DriverError(f"{self.info.serial}: camera dimensions are unavailable")
        b = n.bounds("BinningHorizontal")
        fr = n.bounds("AcquisitionFrameRate") or n.bounds("AcquisitionFrameRateAbs")
        tick = _first(n, "TimestampTickFrequency", "GevTimestampTickFrequency")
        if not tick:
            increment_ns = n.value("TimestampIncrement")
            tick = 1e9 / float(increment_ns) if increment_ns else None
        return base.Capabilities(
            width_max=int(width), height_max=int(height),
            pixel_formats=tuple(fmt for fmt in n.entries("PixelFormat") if fmt in FORMATS),
            binning_factors=tuple(range(int(b[0]), int(b[1]) + 1)) if b else (1,),
            roi_increments=tuple(n.inc(x) for x in ("Width", "Height", "OffsetX", "OffsetY")),
            fps_max=fr[1] if fr else None,
            exposure_us_range=n.bounds("ExposureTime") or n.bounds("ExposureTimeAbs"),
            gain_db_range=n.bounds("Gain"), lines=n.entries("LineSelector"),
            metadata=frozenset(k for k, names in _CHUNKS.items() if any(x in n.entries("ChunkSelector") for x in names)),
            tick_hz=float(tick) if tick else None,
            trigger=n.writable("TriggerMode"))

    def _set_first(self, names: tuple[str, ...], value: Any) -> bool:
        return any(self.n.set(name, value) for name in names)

    def _read_back(self) -> dict[str, Any]:
        n = self.n
        return {"exposure_us": _first(n, "ExposureTime", "ExposureTimeAbs"), "gain_db": n.value("Gain"),
                "fps": _first(n, "AcquisitionResultingFrameRate", "ResultingFrameRate",
                              "AcquisitionFrameRate", "AcquisitionFrameRateAbs"),
                "binning": (n.value("BinningHorizontal", 1), n.value("BinningVertical", 1)),
                "roi": (n.value("OffsetX", 0), n.value("OffsetY", 0), n.value("Width"), n.value("Height")),
                "pixel_format": n.value("PixelFormat")}

    def apply(self, settings: base.ImageSettings) -> base.Applied:
        n = self.n
        warnings: list[str] = []
        if settings.pixel_format not in self.caps.pixel_formats or not n.set("PixelFormat", settings.pixel_format):
            raise base.DriverError(f"{self.info.serial}: {settings.pixel_format} pixel format could not be selected")
        n.set("AcquisitionMode", "Continuous")
        n.set("TriggerSelector", "FrameStart")
        n.set("TriggerMode", "Off")
        bh, bv = settings.binning
        for key, value in (("BinningHorizontal", bh), ("BinningVertical", bv)):
            if value != 1 and not n.set(key, value):
                raise base.DriverError(f"{self.info.serial}: {key}={value} could not be set")
            if value == 1:
                n.set(key, 1)
        n.set("OffsetX", 0)
        n.set("OffsetY", 0)
        if settings.roi is None:
            for key in ("Width", "Height"):
                b = n.bounds(key)
                if b:
                    n.set(key, int(b[1]))
        else:
            x, y, w, h = settings.roi
            for key, val in (("Width", w), ("Height", h), ("OffsetX", x), ("OffsetY", y)):
                b = n.bounds(key)
                if b:
                    val = max(int(b[0]), min(int(b[1]), int(val)))
                    val = int(b[0]) + (val - int(b[0])) // n.inc(key) * n.inc(key)
                if not n.set(key, int(val)):
                    raise base.DriverError(f"{self.info.serial}: {key} could not be set")
        if settings.exposure_us is not None and not self._set_first(("ExposureTime", "ExposureTimeAbs"),
                                                                     float(settings.exposure_us)):
            warnings.append("exposure setting was not accepted")
        if settings.gain_db is not None and not n.set("Gain", float(settings.gain_db)):
            warnings.append("gain setting was not accepted")
        if settings.fps is not None:
            n.set("AcquisitionFrameRateEnable", True)
            if not self._set_first(("AcquisitionFrameRate", "AcquisitionFrameRateAbs"), float(settings.fps)):
                warnings.append("frame rate setting was not accepted")
        self._settings = settings
        values = self._read_back()
        for key, wanted in (("exposure_us", settings.exposure_us), ("gain_db", settings.gain_db),
                            ("fps", settings.fps)):
            got = values[key]
            if wanted is not None and got is not None and abs(float(got) - wanted) > max(0.1, wanted * 0.002):
                warnings.append(f"{key}: camera kept {got}, requested {wanted}")
        return base.Applied(values, warnings)

    def lock_fixed(self) -> list[str]:
        n = self.n
        for key in ("ExposureAuto", "GainAuto", "BalanceWhiteAuto", "AcquisitionFrameRateAuto"):
            if n.value(key) is not None:
                n.set(key, "Off")
        for key, value in (("GammaEnable", False), ("LUTEnable", False), ("Gamma", 1.0),
                           ("SharpnessEnable", False), ("BlackLevel", 0.0)):
            if n.value(key) is not None:
                n.set(key, value)
        bad = [f"{key}={n.value(key)}" for key in ("ExposureAuto", "GainAuto", "BalanceWhiteAuto",
                                                 "AcquisitionFrameRateAuto")
               if n.value(key) is not None and n.value(key) != "Off"]
        for key in ("GammaEnable", "LUTEnable", "SharpnessEnable"):
            if n.value(key) is True:
                bad.append(f"{key}=True")
        if n.value("GammaEnable") is not False and n.value("Gamma") not in (None, 1.0):
            bad.append(f"Gamma={n.value('Gamma')}")
        return bad

    def configure_io(self, io: base.IoConfig) -> base.Applied:
        n = self.n
        if io.clock != "free-run" and "trigger_in" not in io.roles:
            raise base.DriverError("trigger_in line is required for an external clock")
        for role, line in io.roles.items():
            if not n.set("LineSelector", line) or n.value("LineSelector") != line:
                raise base.DriverError(f"{line}: LineSelector was not accepted")
            direction = "Input" if role.endswith("_in") else "Output"
            if n.writable("LineMode") and (not n.set("LineMode", direction) or n.value("LineMode") != direction):
                raise base.DriverError(f"{line}: LineMode={direction} was not accepted")
            if role == "exposure_out" and (not n.set("LineSource", "ExposureActive")
                                           or n.value("LineSource") != "ExposureActive"):
                raise base.DriverError(f"{line}: ExposureActive was not accepted")
        n.set("TriggerSelector", "FrameStart")
        trigger = "Off" if io.clock == "free-run" else "On"
        if trigger == "On":
            for key, val in (("TriggerActivation", "RisingEdge"), ("TriggerSource", io.roles["trigger_in"])):
                if not n.set(key, val) or n.value(key) != val:
                    raise base.DriverError(f"{key}={val} was not accepted")
        if n.writable("TriggerMode") and (not n.set("TriggerMode", trigger) or n.value("TriggerMode") != trigger):
            raise base.DriverError(f"TriggerMode={trigger} was not accepted")
        self._io = io
        return base.Applied({"trigger_mode": n.value("TriggerMode"), "trigger_source": n.value("TriggerSource")})

    def enable_metadata(self, want: set[base.MetaField]) -> set[base.MetaField]:
        n = self.n
        enabled: set[base.MetaField] = set()
        available = n.entries("ChunkSelector")
        if not n.set("ChunkModeActive", bool(want)):
            self._metadata = set()
            return set()
        for field, selectors in _CHUNKS.items():
            sel = next((name for name in selectors if name in available), None)
            if sel is not None and n.set("ChunkSelector", sel) and n.set("ChunkEnable", field in want):
                if field in want and n.value("ChunkEnable") is True:
                    enabled.add(field)
        self._metadata = enabled
        return set(enabled)

    def start(self, buffers_bytes: int) -> None:
        if self._started:
            return
        w, h = int(self.n.value("Width", 1)), int(self.n.value("Height", 1))
        requested = max(8, min(600, buffers_bytes // max(1, w * h)))
        self.ia.num_buffers = max(self.ia.min_num_buffers, requested)
        stream = self._stream_nodes()
        if stream is not None and stream.value("StreamBufferHandlingMode") is not None:
            stream.set("StreamBufferHandlingMode", "OldestFirst")
            mode = stream.value("StreamBufferHandlingMode")
            if mode != "OldestFirst":
                raise base.DriverError(f"{self.info.serial}: stream buffer mode {mode} may discard frames")
        self._buffers_bytes = buffers_bytes
        self._delivered = 0
        try:
            self.ia.start()
        except Exception as exc:  # noqa: BLE001
            raise base.DeviceLost(f"{self.info.serial}: could not start GenTL stream: {exc}") from exc
        self._started = True
        self._stream_base = self._stream_counters()

    def _chunk(self, field: base.MetaField):
        if field not in self._metadata:
            return None
        return _first(self.n, *_CHUNK_VALUES[field])

    def retrieve(self, timeout_s: float) -> base.Frame | base.Timeout | base.GrabFailed:
        if not self._started:
            raise base.DriverError("retrieve() before start()")
        t0 = time.monotonic()
        try:
            buffer = self.ia.try_fetch(timeout=timeout_s)
        except Exception as exc:  # noqa: BLE001 - GenTL producer exceptions are vendor-specific
            self._started = False
            self._notify_removed()
            raise base.DeviceLost(f"{self.info.serial}: GenTL stream failed: {exc}") from exc
        if buffer is None:
            return base.Timeout(time.monotonic() - t0)
        try:
            components = buffer.payload.components
            if len(components) != 1:
                return base.GrabFailed(f"expected one image component, got {len(components)}")
            component = components[0]
            width, height = int(component.width), int(component.height)
            fmt = self.n.value("PixelFormat")
            data = component.data
            if fmt not in FORMATS or component.data_format != fmt or data is None:
                return base.GrabFailed(f"unsupported payload: {fmt}, {component.data_format}")
            layout = pixel_spec(fmt)
            if layout.packed:
                if data.dtype != np.uint8:
                    return base.GrabFailed(f"{fmt} packed payload must contain bytes")
                try:
                    pixels = unpack(data, fmt, width, height)
                except ValueError as exc:
                    return base.GrabFailed(str(exc))
            else:
                if data.dtype != layout.dtype or data.size != width * height * layout.channels:
                    return base.GrabFailed(f"{fmt} payload has invalid dtype or length")
                pixels = data.reshape(layout.shape(width, height))
            ts = self._chunk(base.MetaField.TIMESTAMP)
            hz = self.caps.tick_hz if ts is not None else None
            frame_id = self._chunk(base.MetaField.FRAME_ID)
            block = _safe(lambda: int(buffer.module.frame_id))
            meta = base.FrameMeta(frame_id=int(frame_id) if frame_id is not None else None,
                                  block_id=block, camera_ts_ticks=int(ts) if ts is not None else None,
                                  tick_hz=hz, exposure_us=self._chunk(base.MetaField.EXPOSURE),
                                  gain_db=self._chunk(base.MetaField.GAIN),
                                  line_status=self._chunk(base.MetaField.LINE_STATUS),
                                  trigger_counter=self._chunk(base.MetaField.COUNTER), crc_ok=None,
                                  width=width, height=height, offset_x=int(self.n.value("OffsetX", 0)),
                                  offset_y=int(self.n.value("OffsetY", 0)), pixel_format=fmt,
                                  significant_bits=layout.significant_bits, segment=self._segment,
                                  tick_reset=(self._delivered == 0 and self._segment > 0 and ts is not None
                                              and self._last_ts is not None and ts < self._last_ts))
            if ts is not None:
                self._last_ts = int(ts)
            self._delivered += 1

            def release():
                try:
                    buffer.queue()
                except Exception as exc:  # noqa: BLE001 - release must not crash acquisition during disconnect
                    log.error(f"{self.info.serial}: GenTL buffer hand-back failed: {exc}")

            frame = base.Frame(pixels, meta, release)
            del pixels
            return frame
        finally:
            # A rejected payload must also be returned to the producer.
            if 'frame' not in locals():
                _safe(buffer.queue)

    def stats(self) -> base.TransportStats:
        current = self._stream_counters()

        def delta(name: str) -> int | None:
            now, old = current[name], self._stream_base.get(name)
            return max(0, now - old) if now is not None and old is not None else None

        dropped, lost = delta("StreamDroppedFrameCount"), delta("StreamLostFrameCount")
        missed = None if dropped is None and lost is None else (dropped or 0) + (lost or 0)
        return base.TransportStats(delivered=self._delivered, missed=missed,
                                   failed_buffers=delta("StreamIncompleteFrameCount"),
                                   link_errors=delta("StreamMissedPacketCount"))

    def stop(self) -> None:
        if self._started:
            self._started = False
            _safe(self.ia.stop)

    def _notify_removed(self) -> None:
        for callback in self._callbacks:
            _safe(callback)

    def reopen(self) -> base.Applied:
        self.stop()
        _safe(self.ia.destroy)
        _safe(self.harvester.reset)
        try:
            self.harvester, self.ia = self.driver.make_acquirer(self.info.serial)
            self.n = _Nodes(self.ia.remote_device.node_map)
            self.caps = self._caps()
            self._segment += 1
            violations = self.lock_fixed()
            if violations:
                raise base.DriverError("fixed settings rejected: " + ", ".join(violations))
            applied = self.apply(self._settings)
            self.configure_io(self._io)
            self.enable_metadata(self._metadata)
            return applied
        except Exception as exc:  # noqa: BLE001
            _safe(self.ia.destroy)
            _safe(self.harvester.reset)
            raise base.DeviceLost(f"{self.info.serial}: reopen failed: {exc}") from exc

    def snapshot_config(self, path: Path) -> None:
        values = {key: self.n.value(key) for key in _SNAPSHOT if self.n.value(key) is not None}
        Path(path).write_text(json.dumps({"route": "gentl", "nodes": values}, indent=1, default=str), encoding="utf-8")

    def raw_node(self, name: str) -> base.RawNode | None:
        value = self.n.value(name)
        if value is None:
            return None
        bounds = self.n.bounds(name)
        return base.RawNode(name, value, self.n.writable(name), self.n.entries(name),
                            bounds[0] if bounds else None, bounds[1] if bounds else None, self.n.inc(name))

    def write_raw_node(self, name: str, value) -> base.RawNode:
        if not self.n.set(name, value) or self.n.value(name) != value:
            raise base.DriverError(f"{name}: write or read-back failed")
        return self.raw_node(name)

    def on_removed(self, callback: Callable[[], None]) -> None:
        self._callbacks.append(callback)

    def close(self) -> None:
        self.stop()
        self._callbacks.clear()
        _safe(self.ia.destroy)
        _safe(self.harvester.reset)


class GenTLDriver:
    route = "gentl"

    def __init__(self, env: Mapping[str, str] | None = None, harvester=None, harvester_factory=None,
                 vendor: str = "flir"):
        if vendor not in ("basler", "flir"):
            raise ValueError(f"GenTL route does not support vendor {vendor!r}")
        self.name = self.vendor = vendor
        self.env = os.environ if env is None else env
        self._factory = harvester_factory
        if harvester is None and harvester_factory is None:
            try:
                from harvesters.core import Harvester
            except ImportError as exc:
                from camrec.install_help import FLIR_PACKAGES, pip_install_command

                raise base.DriverError(f"the Python GenTL bridge (harvesters) is missing for {vendor} cameras. "
                                       f"Install it with: {pip_install_command(FLIR_PACKAGES)}") from exc
            self._factory = Harvester
        self._paths = _cti_paths(self.env, vendor) if harvester is None else []
        if harvester is None and not self._paths and harvester_factory is None:
            producer = "Spinnaker" if vendor == "flir" else "Basler"
            raise base.DriverError(f"{producer} GenTL producer (.cti file) not found. Install the {producer} SDK, "
                                   "then choose its .cti file in camrec's 'Check & fix' tab "
                                   "or set CAMREC_GENTL_CTI to its full path")
        for path in self._paths:
            if not path.is_file() or not allowed_producer(path.name, vendor):
                raise base.DriverError(f"{vendor} session requires its own GenTL producer: {path}")
        self.harvester = harvester if harvester is not None else self._new_harvester()
        self.refresh()

    def _new_harvester(self):
        try:
            h = self._factory()
            for path in self._paths:
                h.add_file(str(path))
            return h
        except Exception as exc:  # noqa: BLE001
            raise base.DriverError(f"{self.vendor} GenTL producer could not be loaded: {exc}") from exc

    def make_acquirer(self, serial: str):
        """Each stream owns a separate Harvester; discovery updates cannot invalidate it."""
        h = self._new_harvester() if self._factory is not None else self.harvester
        try:
            if h is not self.harvester:
                h.update()
            device = next((d for d in h.device_info_list
                           if str(d.property_dict.get("serial_number")) == serial
                           and _matches_vendor(str(d.property_dict.get("vendor", "")), self.vendor)), None)
            if device is None:
                raise base.DeviceNotFound(f"no {self.vendor} camera with serial {serial!r}")
            return h, h.create(device)
        except Exception:
            if h is not self.harvester:
                _safe(h.reset)
            raise

    def refresh(self) -> None:
        try:
            self.harvester.update()
        except Exception as exc:  # noqa: BLE001
            raise base.DriverError(f"GenTL discovery failed: {exc}") from exc

    def _devices(self):
        return [d for d in self.harvester.device_info_list
                if _matches_vendor(str(d.property_dict.get("vendor", "")), self.vendor)]

    def find(self, serial: str):
        return next((d for d in self._devices() if str(d.property_dict.get("serial_number")) == serial), None)

    def _info(self, device) -> base.DeviceInfo:
        d = device.property_dict
        transport = str(d.get("tl_type", "")).upper()
        return base.DeviceInfo(vendor=self.vendor, model=str(d.get("model", "")),
                               serial=str(d.get("serial_number", "")),
                               interface=_INTERFACE.get(transport, transport.lower() or "unknown"),
                               firmware=str(d.get("version") or ""), user_id=str(d.get("user_defined_name") or ""),
                               route="gentl")

    def enumerate(self) -> list[base.DeviceInfo]:
        self.refresh()
        return [self._info(d) for d in self._devices()]

    def open(self, serial: str) -> GenTLHandle:
        self.refresh()
        device = self.find(serial)
        if device is None:
            raise base.DeviceNotFound(f"no {self.vendor} camera with serial {serial!r}")
        try:
            return GenTLHandle(self, self._info(device))
        except Exception as exc:  # noqa: BLE001
            raise base.DriverError(f"{serial}: cannot open GenTL camera: {exc}") from exc

    def close(self) -> None:
        _safe(self.harvester.reset)
