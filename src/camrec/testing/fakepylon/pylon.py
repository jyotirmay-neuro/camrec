"""Fake `pypylon.pylon` module. See `camrec.testing.fakepylon` for how to install it.

Behaviour that matters to the recorder and is modelled faithfully:
- a missing node returns a `PlaceholderParameter` (pypylon >= 26.6) unless `placeholder_nodes=False`;
  nodes expose IsReadable/IsWritable/IsValid like real pypylon (there is no IsAvailable method);
- chunk data exists on a grab result only for chunks enabled before grabbing;
- FrameID skips frames dropped inside the camera while BlockID stays continuous;
- camera timestamps advance by tick_hz / fps · (1 + clock_ppm·1e-6) per frame;
- `cam.fake.gate` holds frames back so a test can deliver an exact number of them.
"""

from __future__ import annotations

import threading
import time
import warnings
from collections.abc import Callable
from typing import Any

import numpy as np

from camrec.testing.specs import FakeCameraSpec, FaultPlan

__version__ = "26.8.0+camrec.fake"

# ---------------------------------------------------------------------------- constants and exceptions

GrabStrategy_OneByOne = 0
GrabStrategy_LatestImageOnly = 1
GrabStrategy_LatestImages = 2
GrabStrategy_UpcomingImage = 3
TimeoutHandling_Return = 0
TimeoutHandling_ThrowException = 1
RegistrationMode_Append = 0
RegistrationMode_ReplaceAll = 1
Cleanup_None = 0
Cleanup_Delete = 1


class GenericException(Exception):
    pass


class RuntimeException(GenericException):
    pass


class LogicalErrorException(GenericException):
    pass


class InvalidArgumentException(GenericException):
    pass


class AccessException(GenericException):
    pass


class TimeoutException(GenericException):
    pass


class ConfigurationEventHandler:
    def OnCameraDeviceRemoved(self, camera):  # noqa: N802 - pylon naming
        pass


# ---------------------------------------------------------------------------- nodes

class Parameter:
    """A GenICam node: Value with validation, access flags, limits, enum entries."""

    def __init__(self, name: str, value: Any = None, *, symbolics: list[str] | None = None,
                 minimum: Any = None, maximum: Any = None, inc: Any = None, writable: bool = True,
                 getter: Callable[[], Any] | None = None, on_set: Callable[[Any], None] | None = None):
        self.name = name
        self._value = value
        self._symbolics = symbolics
        self._min, self._max, self._inc = minimum, maximum, inc
        self._writable = writable
        self._getter = getter
        self._on_set = on_set

    @staticmethod
    def _resolve(v):
        return v() if callable(v) else v

    @property
    def Symbolics(self):  # noqa: N802
        return list(self._symbolics or [])

    @property
    def Min(self):  # noqa: N802
        return self._resolve(self._min)

    @property
    def Max(self):  # noqa: N802
        return self._resolve(self._max)

    @property
    def Inc(self):  # noqa: N802
        return self._resolve(self._inc) or 1

    def IsValid(self):  # noqa: N802
        return True

    def IsReadable(self):  # noqa: N802
        return True

    def IsWritable(self):  # noqa: N802
        return self._writable

    @property
    def Value(self):  # noqa: N802
        return self._getter() if self._getter else self._value

    @Value.setter
    def Value(self, value):  # noqa: N802
        if not self._writable:
            raise AccessException(f"Node {self.name} is not writable")
        if self._symbolics is not None:
            value = str(value)
            if value not in self._symbolics:
                raise InvalidArgumentException(f"{value!r} is not an entry of {self.name}")
        elif isinstance(self._value, bool) or isinstance(value, bool):
            value = bool(value)
        elif self._min is not None or self._max is not None:
            mn, mx = self.Min, self.Max
            if (mn is not None and value < mn) or (mx is not None and value > mx):
                raise InvalidArgumentException(f"{self.name}={value} outside [{mn}, {mx}]")
            if isinstance(self._value, int) and not isinstance(self._value, bool):
                value = int(value)
        self._value = value
        if self._on_set:
            self._on_set(value)

    def GetValue(self):  # noqa: N802
        return self.Value

    def SetValue(self, value):  # noqa: N802
        self.Value = value


class PlaceholderParameter:
    """What pypylon >= 26.6 returns for a node the camera does not have."""

    def __init__(self, name: str):
        self.name = name

    def IsValid(self):  # noqa: N802
        return False

    def IsReadable(self):  # noqa: N802
        return False

    def IsWritable(self):  # noqa: N802
        return False

    def _fail(self, *_a):
        raise LogicalErrorException(f"Node {self.name} does not exist on this camera")

    Value = property(_fail, _fail)
    Symbolics = property(_fail)
    Min = property(_fail)
    Max = property(_fail)
    Inc = property(_fail)
    GetValue = _fail
    SetValue = _fail


# ---------------------------------------------------------------------------- frames

def make_frame(seed: int, frame_id: int, height: int, width: int) -> np.ndarray:
    """Deterministic test image: sensor-like noise plus a bright square that moves with frame_id."""
    rng = np.random.default_rng([seed & 0xFFFFFFFF, frame_id & 0xFFFFFFFF])
    img = rng.integers(8, 72, size=(height, width), dtype=np.uint8)
    side = max(2, min(height, width) // 4)
    x = (frame_id * 2) % max(1, width - side)
    y = (frame_id // 3) % max(1, height - side)
    img[y:y + side, x:x + side] = 200
    return img


class Gate:
    """Holds frames back. open() releases all frames from now on; open(n) releases exactly n more."""

    def __init__(self, is_open: bool = False):
        self._cv = threading.Condition()
        self._remaining: int | None = None if is_open else 0

    def open(self, n: int | None = None):
        with self._cv:
            self._remaining = None if n is None else n
            self._cv.notify_all()

    def close(self):
        with self._cv:
            self._remaining = 0

    def take(self, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        with self._cv:
            while self._remaining == 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(left)
            if self._remaining is not None:
                self._remaining -= 1
            return True


CHUNK_NODES = {"Timestamp": "ChunkTimestamp", "FrameID": "ChunkFrameID", "ExposureTime": "ChunkExposureTime",
               "Gain": "ChunkGain", "PayloadCRC16": "ChunkPayloadCRC16", "LineStatusAll": "ChunkLineStatusAll",
               "CounterValue": "ChunkCounterValue"}


class _ChunkValue:
    def __init__(self, value):
        self.Value = value

    def GetValue(self):  # noqa: N802
        return self.Value


class GrabResult:
    def __init__(self, array: np.ndarray, *, block_id: int, frame_id: int, timestamp: int, offset_x: int,
                 offset_y: int, chunks: dict[str, Any]):
        self._array = array
        self.BlockID = block_id
        self.ID = block_id
        self.ImageNumber = frame_id + 1
        self.TimeStamp = timestamp
        self.Width = array.shape[1]
        self.Height = array.shape[0]
        self.OffsetX = offset_x
        self.OffsetY = offset_y
        self.ErrorCode = 0
        self.ErrorDescription = ""
        self._chunks = chunks
        self._released = False

    def __getattr__(self, name):
        if name.startswith("Chunk"):
            chunks = self.__dict__.get("_chunks", {})
            if name in chunks:
                return _ChunkValue(chunks[name])
            raise AttributeError(f"no attribute '{name}' in GrabResult")
        raise AttributeError(name)

    def IsValid(self):  # noqa: N802
        return not self._released

    def GrabSucceeded(self):  # noqa: N802
        return True

    def HasCRC(self):  # noqa: N802
        return "ChunkPayloadCRC16" in self._chunks

    def CheckCRC(self):  # noqa: N802
        return True

    def GetArrayZeroCopy(self):  # noqa: N802
        arr = self._array.view()
        arr.flags.writeable = False

        class _Ctx:
            def __enter__(self_inner):
                return arr

            def __exit__(self_inner, *exc):
                return False
        return _Ctx()

    @property
    def Array(self):  # noqa: N802
        return self._array.copy()

    def GetArray(self):  # noqa: N802
        return self._array.copy()

    def Release(self):  # noqa: N802
        self._released = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.Release()
        return False


# ---------------------------------------------------------------------------- the fake device

class FakeCamera:
    """Device state that survives InstantCamera objects (so a reconnect finds the same camera)."""

    def __init__(self, spec: FakeCameraSpec, faults: FaultPlan, clock: str):
        self.spec = spec
        self.faults = faults
        self.clock = clock
        self.lock = threading.RLock()
        self.gate = Gate(is_open=False)
        self.removed = False
        self.handlers: list[ConfigurationEventHandler] = []
        self.owner = None
        self.delivered = 0
        self._next_frame_id = 0
        self._drop = set(faults.drop_frame_ids or [])
        self._t_last = None
        self.binning = {"Sensor": [1, 1], "Region1": [1, 1]}
        self.chunks_enabled: set[str] = set()
        self.stats = {"Statistic_Missed_Frame_Count": 0, "Statistic_Failed_Buffer_Count": 0,
                      "Statistic_Total_Buffer_Count": 0, "Statistic_Resynchronization_Count": 0}
        self.nodes: dict[str, Parameter] = {}
        self._build_nodes()

    # -- geometry
    def bin_h(self):
        return self.binning["Sensor"][0] * self.binning["Region1"][0]

    def bin_v(self):
        return self.binning["Sensor"][1] * self.binning["Region1"][1]

    def width_max(self):
        return self.spec.width // self.bin_h()

    def height_max(self):
        return self.spec.height // self.bin_v()

    def _clamp_roi(self):
        w, h = self.nodes["Width"], self.nodes["Height"]
        w._value = min(int(w._value), self.width_max())
        h._value = min(int(h._value), self.height_max())
        for off, size, mx in (("OffsetX", w, self.width_max), ("OffsetY", h, self.height_max)):
            n = self.nodes[off]
            n._value = min(int(n._value), mx() - int(size._value))

    def _build_nodes(self):
        s = self.spec
        add = self._add
        selector = {"value": "Region1"}

        def set_bin(axis):
            def _set(v):
                self.binning[selector["value"]][axis] = int(v)
                self._clamp_roi()
            return _set

        def get_bin(axis):
            return lambda: self.binning[selector["value"]][axis]

        add("DeviceModelName", s.model, writable=False)
        add("DeviceSerialNumber", s.serial, writable=False)
        add("DeviceVendorName", "Basler" if s.vendor == "basler" else s.vendor, writable=False)
        add("DeviceFirmwareVersion", s.firmware, writable=False)
        add("DeviceScanType", "Linescan" if s.scan_type == "linescan" else "Areascan", writable=False)
        add("SensorWidth", s.width, writable=False)
        add("SensorHeight", s.height, writable=False)
        add("WidthMax", None, getter=self.width_max, writable=False)
        add("HeightMax", None, getter=self.height_max, writable=False)
        add("Width", s.width, minimum=4, maximum=self.width_max, inc=1, on_set=lambda v: self._clamp_roi())
        add("Height", s.height, minimum=4, maximum=self.height_max, inc=1, on_set=lambda v: self._clamp_roi())
        add("OffsetX", 0, minimum=0, maximum=lambda: self.width_max() - int(self.nodes["Width"].Value), inc=1)
        add("OffsetY", 0, minimum=0, maximum=lambda: self.height_max() - int(self.nodes["Height"].Value), inc=1)
        add("PixelFormat", s.pixel_format, symbolics=sorted({"Mono8", s.pixel_format}))
        add("AcquisitionMode", "Continuous", symbolics=["Continuous", "SingleFrame"])
        add("ExposureAuto", "Off", symbolics=["Off", "Once", "Continuous"])
        add("GainAuto", "Off", symbolics=["Off", "Once", "Continuous"])
        add("TriggerSelector", "FrameStart", symbolics=["FrameStart", "FrameBurstStart"])
        add("TriggerMode", "Off", symbolics=["Off", "On"])
        add("TriggerSource", "Line1", symbolics=["Line1", "Line2", "Line3", "Software"])
        add("TriggerActivation", "RisingEdge",
            symbolics=["RisingEdge", "FallingEdge", "AnyEdge", "LevelHigh", "LevelLow"])
        add("LUTEnable", False)
        add("Gamma", 1.0, minimum=0.0, maximum=4.0)
        add("BslBrightness", 0.0, minimum=-1.0, maximum=1.0)
        add("BslContrast", 0.0, minimum=-1.0, maximum=1.0)
        add("BslContrastMode", "Linear", symbolics=["Linear", "SCurve"])
        add("DigitalShift", 0, minimum=0, maximum=4)
        add("BlackLevel", 0.0, minimum=0.0, maximum=32.0)
        add("BinningSelector", "Region1", symbolics=["Sensor", "Region1"],
            on_set=lambda v: selector.__setitem__("value", str(v)))
        add("BinningHorizontal", None, minimum=1, maximum=4, getter=get_bin(0), on_set=set_bin(0))
        add("BinningVertical", None, minimum=1, maximum=4, getter=get_bin(1), on_set=set_bin(1))
        self.nodes["BinningHorizontal"]._value = 1
        self.nodes["BinningVertical"]._value = 1
        add("BinningHorizontalMode", "Sum", symbolics=["Sum", "Average"])
        add("BinningVerticalMode", "Sum", symbolics=["Sum", "Average"])
        add("ExposureTime", 5000.0, minimum=21.0, maximum=10_000_000.0)
        add("Gain", 0.0, minimum=0.0, maximum=24.0)
        add("AcquisitionFrameRateEnable", True)
        add("AcquisitionFrameRate", float(s.fps), minimum=0.1, maximum=1000.0)
        add("ResultingFrameRate", None, getter=self.fps, writable=False)
        add("ChunkModeActive", False)
        selectors = list(CHUNK_NODES)
        chunk_sel = {"value": selectors[0]}
        add("ChunkSelector", selectors[0], symbolics=selectors, on_set=lambda v: chunk_sel.__setitem__("value", v))
        add("ChunkEnable", False, getter=lambda: chunk_sel["value"] in self.chunks_enabled,
            on_set=lambda v: (self.chunks_enabled.add if v else self.chunks_enabled.discard)(chunk_sel["value"]))
        add("DeviceLinkSpeed", 400_000_000, writable=False)
        add("DeviceLinkThroughputLimitMode", "On", symbolics=["On", "Off"])
        add("DeviceLinkThroughputLimit", 360_000_000, minimum=1_000_000, maximum=400_000_000)
        add("BslUSBSpeedMode", "SuperSpeed", writable=False)
        add("DeviceTemperature", 40.0, writable=False)
        add("BsliTransferDroppedBlockCount", 0, writable=False)
        add("BsliNumUsbLnkErrors", 0, writable=False)
        add("BsliNumUsbPhyErrors", 0, writable=False)
        if s.interface == "gige":
            add("GevTimestampTickFrequency", int(s.tick_hz), writable=False)
        elif s.tick_hz != 1e9:
            add("TimestampTickFrequency", int(s.tick_hz), writable=False)
        for name, value in (s.nodes or {}).items():
            if value is None:
                self.nodes.pop(name, None)
            elif isinstance(value, list):
                if name == "ChunkSelector":
                    self.nodes[name]._symbolics = list(value)
                    self.nodes[name]._value = value[0]
                else:
                    add(name, value[0], symbolics=list(value))
            else:
                add(name, value)

    def _add(self, name, value, **kw):
        self.nodes[name] = Parameter(name, value, **kw)

    def fps(self) -> float:
        if self.nodes["AcquisitionFrameRateEnable"].Value:
            return float(self.nodes["AcquisitionFrameRate"].Value)
        return float(self.spec.fps)

    # -- grabbing
    def next_result(self, timeout_ms: int) -> GrabResult:
        if not self.gate.take(timeout_ms / 1000.0):
            raise TimeoutException(f"no frame within {timeout_ms} ms")
        with self.lock:
            if self.removed:
                raise RuntimeException("The device has been removed from the PC")
            while self._next_frame_id in self._drop:
                self._drop.discard(self._next_frame_id)
                self._next_frame_id += 1
                self.nodes["BsliTransferDroppedBlockCount"]._value += 1
            fid = self._next_frame_id
            self._next_frame_id += 1
            period_ticks = round(self.spec.tick_hz / self.fps() * (1 + self.spec.clock_ppm * 1e-6))
            ts = self.spec.t0_ticks + fid * period_ticks
            w, h = int(self.nodes["Width"].Value), int(self.nodes["Height"].Value)
            ox, oy = int(self.nodes["OffsetX"].Value), int(self.nodes["OffsetY"].Value)
            full = make_frame(self.spec.seed, fid, self.height_max(), self.width_max())
            arr = np.ascontiguousarray(full[oy:oy + h, ox:ox + w])
            chunks = {}
            if self.nodes["ChunkModeActive"].Value:
                values = {"Timestamp": ts, "FrameID": fid, "ExposureTime": float(self.nodes["ExposureTime"].Value),
                          "Gain": float(self.nodes["Gain"].Value), "PayloadCRC16": 0, "LineStatusAll": 0,
                          "CounterValue": fid}
                for sel in self.chunks_enabled:
                    chunks[CHUNK_NODES[sel]] = values[sel]
            block = self.delivered
            self.delivered += 1
            self.stats["Statistic_Total_Buffer_Count"] += 1
        if self.clock == "real":
            now = time.monotonic()
            if self._t_last is not None:
                time.sleep(max(0.0, self._t_last + 1.0 / self.fps() - now))
            self._t_last = time.monotonic()
        return GrabResult(arr, block_id=block, frame_id=fid, timestamp=ts, offset_x=ox, offset_y=oy, chunks=chunks)

    def remove(self):
        with self.lock:
            self.removed = True
        owner = self.owner
        for h in list(self.handlers):
            h.OnCameraDeviceRemoved(owner)


# ---------------------------------------------------------------------------- registry and factory

_REGISTRY: dict[str, FakeCamera] = {}
_PLACEHOLDERS = True


def configure(cameras: list[FakeCameraSpec], faults: dict[str, FaultPlan], placeholder_nodes: bool = True,
              clock: str = "virtual") -> None:
    global _PLACEHOLDERS
    _REGISTRY.clear()
    _PLACEHOLDERS = placeholder_nodes
    for spec in cameras:
        _REGISTRY[spec.serial] = FakeCamera(spec, faults.get(spec.serial) or FaultPlan(), clock)


def fake_camera(serial: str) -> FakeCamera:
    return _REGISTRY[serial]


class DeviceInfo:
    def __init__(self, cam: FakeCamera):
        self._cam = cam

    def GetSerialNumber(self):  # noqa: N802
        return self._cam.spec.serial

    def GetModelName(self):  # noqa: N802
        return self._cam.spec.model

    def GetVendorName(self):  # noqa: N802
        return "Basler"

    def GetDeviceClass(self):  # noqa: N802
        return "BaslerGigE" if self._cam.spec.interface == "gige" else "BaslerUsb"

    def GetFriendlyName(self):  # noqa: N802
        return f"{self._cam.spec.model} ({self._cam.spec.serial})"

    def GetUserDefinedName(self):  # noqa: N802
        return ""


class TlFactory:
    _instance = None

    @classmethod
    def GetInstance(cls):  # noqa: N802
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def EnumerateDevices(self):  # noqa: N802
        return [DeviceInfo(c) for c in _REGISTRY.values() if c.spec.vendor == "basler" and not c.removed]

    def CreateDevice(self, info: DeviceInfo):  # noqa: N802
        return info._cam


class _StreamGrabberNodeMap:
    def __init__(self, cam: FakeCamera):
        self._cam = cam

    def GetNode(self, name):  # noqa: N802
        if name not in self._cam.stats:
            raise LogicalErrorException(f"Node {name} not in stream grabber node map")
        return Parameter(name, getter=lambda: self._cam.stats[name], writable=False)


class InstantCamera:
    def __init__(self, device: FakeCamera | None = None):
        object.__setattr__(self, "fake", device)
        object.__setattr__(self, "_open", False)
        object.__setattr__(self, "_grabbing", False)
        object.__setattr__(self, "MaxNumBuffer", Parameter("MaxNumBuffer", 10, minimum=1, maximum=4096))
        if device is not None:
            device.owner = self

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        dev = object.__getattribute__(self, "fake")
        if dev is not None and name in dev.nodes:
            return dev.nodes[name]
        if _PLACEHOLDERS:
            return PlaceholderParameter(name)
        raise AttributeError(f"The camera has no node {name}")

    def __setattr__(self, name, value):
        dev = object.__getattribute__(self, "fake")
        if dev is not None and name in dev.nodes:
            warnings.warn(f"Setting a feature value by direct assignment is deprecated. Use <nodemap>.{name}.Value",
                          DeprecationWarning, stacklevel=2)
            dev.nodes[name].Value = value
            return
        object.__setattr__(self, name, value)

    def Attach(self, device):  # noqa: N802
        object.__setattr__(self, "fake", device)
        device.owner = self

    def RegisterConfiguration(self, handler, mode, cleanup):  # noqa: N802
        if mode == RegistrationMode_ReplaceAll:
            self.fake.handlers.clear()
        if handler is not None:
            self.fake.handlers.append(handler)

    def Open(self):  # noqa: N802
        if self.fake.removed:
            raise RuntimeException("The device has been removed from the PC")
        object.__setattr__(self, "_open", True)

    def IsOpen(self):  # noqa: N802
        return self._open

    def Close(self):  # noqa: N802
        self.StopGrabbing()
        object.__setattr__(self, "_open", False)

    def DestroyDevice(self):  # noqa: N802
        object.__setattr__(self, "_open", False)

    def IsCameraDeviceRemoved(self):  # noqa: N802
        return self.fake.removed

    def StartGrabbing(self, strategy=GrabStrategy_OneByOne, *args):  # noqa: N802
        if not self._open:
            raise LogicalErrorException("Camera is not open")
        object.__setattr__(self, "_grabbing", True)

    def StopGrabbing(self):  # noqa: N802
        object.__setattr__(self, "_grabbing", False)

    def IsGrabbing(self):  # noqa: N802
        return self._grabbing

    def RetrieveResult(self, timeout_ms, handling=TimeoutHandling_ThrowException):  # noqa: N802
        if not self._grabbing:
            raise RuntimeException("The grab is not running")
        if self.fake.removed:
            raise RuntimeException("The device has been removed from the PC")
        try:
            return self.fake.next_result(int(timeout_ms))
        except TimeoutException:
            if handling == TimeoutHandling_Return:
                return None
            raise

    def GetStreamGrabberNodeMap(self):  # noqa: N802
        return _StreamGrabberNodeMap(self.fake)

    def GetDeviceInfo(self):  # noqa: N802
        return DeviceInfo(self.fake)
