"""The fake camera itself: nodes, frames, faults. Shared by `fakepylon` (pypylon surface for v5.4) and the
fake driver (camrec's own CameraDriver contract), so both see exactly the same camera.

Behaviour modelled on purpose:
- frames are a pure function of (seed, frame_id); frames come at fps·(1 + clock_ppm·1e-6) per true second and timestamps
  count true time (tick_hz per second), so the camera's own clock error shows up in the measured rate;
- frames dropped inside the camera skip FrameID while BlockID (transfer counter) stays continuous;
- a host stall longer than the camera buffer drops the *newest* frames (the camera keeps the oldest);
- a disconnect removes the device; after a reconnect the counters (FrameID, BlockID, ticks) restart;
- runtime commands (e.g. "disconnect") arrive through the rig's control channel, also from other processes.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from camrec.testing.specs import FakeCameraSpec, FaultPlan

# ---------------------------------------------------------------------------- GenICam-style errors and nodes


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


class Parameter:
    """A GenICam node: Value with validation, access flags, limits, enum entries (pypylon-shaped)."""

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
        raise LogicalErrorException(f"PlaceholderParameter: Cannot get value of 'Camera/{self.name}'")

    Value = property(_fail, _fail)
    Symbolics = property(_fail)
    Min = property(_fail)
    Max = property(_fail)
    Inc = property(_fail)
    GetValue = _fail
    SetValue = _fail


# ---------------------------------------------------------------------------- frames and gate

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


@dataclass
class RawFrame:
    array: np.ndarray
    frame_id: int
    block_id: int
    timestamp: int
    offset_x: int
    offset_y: int
    chunks: dict[str, Any]          # chunk node name -> value, only for enabled chunks
    reset: bool                     # first frame after a reconnect: counters restarted


# ---------------------------------------------------------------------------- the device

class FakeDevice:
    """Device state that survives handles (so a reconnect finds the same camera)."""

    camera_buffer_frames = 8          # frames the camera can hold while the host does not read

    def __init__(self, spec: FakeCameraSpec, faults: FaultPlan | None = None, clock: str = "virtual",
                 control=None, external_pulses: dict | None = None, line_toggles: dict | None = None):
        self.spec = spec
        self.faults = faults or FaultPlan()
        self.clock = clock
        self.control = control          # camrec.testing.rig.ControlChannel or None
        self.external_pulses = external_pulses
        self.line_toggles = line_toggles or {}
        self._pulse_slot = 0
        self._pulse_index = 0
        self._line_bits = 0
        self.lock = threading.RLock()
        self.gate = Gate(is_open=False)
        self.removed = False
        self.removed_until: float | None = None
        self.handlers: list[Any] = []            # objects with OnCameraDeviceRemoved(owner) (pylon style)
        self.owner = None
        self.delivered = 0                       # since the last (re)connect
        self.dropped = 0                         # dropped inside the camera since the last (re)connect
        self.total_delivered = 0
        self._next_frame_id = 0
        self._drop = set(self.faults.drop_frame_ids or [])
        self._stall_done = False
        self._disconnect_done = False
        self._reset_pending = False
        self._t_last = None
        self._t0 = spec.t0_ticks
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

    def _add(self, name, value, **kw):
        self.nodes[name] = Parameter(name, value, **kw)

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

        vendor_name = {"basler": "Basler", "flir": "Teledyne FLIR"}.get(s.vendor, s.vendor)
        add("DeviceModelName", s.model, writable=False)
        add("DeviceSerialNumber", s.serial, writable=False)
        add("DeviceVendorName", vendor_name, writable=False)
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
        add("ExposureMode", "Timed", symbolics=["Timed", "TriggerWidth"])
        add("LineMode", "Input", symbolics=["Input", "Output"])
        add("LineSource", "Off", symbolics=["Off", "ExposureActive", "FrameTriggerWait", "UserOutput1"])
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
        add("LineSelector", "Line1", symbolics=["Line1", "Line2", "Line3"])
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

    def fps(self) -> float:
        if self.nodes["AcquisitionFrameRateEnable"].Value:
            return float(self.nodes["AcquisitionFrameRate"].Value)
        return float(self.spec.fps)

    def true_fps(self) -> float:
        """Frames per true second: the camera's frame clock is off by clock_ppm (a fast crystal makes more
        frames); the timestamp counter counts true time, so the recorder measures this rate."""
        return self.fps() * (1 + self.spec.clock_ppm * 1e-6)

    def chunk_selectors(self) -> list[str]:
        n = self.nodes.get("ChunkSelector")
        return n.Symbolics if n is not None else []

    # -- runtime control and faults
    def poll_control(self) -> None:
        if self.control is None:
            return
        for cmd in self.control.read_new():
            if cmd.get("serial") not in (None, self.spec.serial):
                continue
            if cmd.get("kind") == "disconnect":
                self.disconnect(cmd.get("for_s"))
            elif cmd.get("kind") == "host_stall":
                self.stall(float(cmd.get("for_s", 3.0)))
            elif cmd.get("kind") == "external_pulses":
                self.external_pulses = {"rate_hz": float(cmd["rate_hz"]), "max_pulses": cmd.get("max_pulses"),
                                        "missing": cmd.get("missing", []), "faults": cmd.get("faults", {})}
            elif cmd.get("kind") == "sync_arm":
                self._pulse_slot = self._pulse_index = 0
            elif cmd.get("kind") == "sync_advance" and self.external_pulses:
                target = round(float(cmd["seconds"]) * float(self.external_pulses["rate_hz"]))
                self._pulse_slot = max(self._pulse_slot, target)
                self._pulse_index = max(self._pulse_index, target)
            elif cmd.get("kind") == "line_toggles":
                self.line_toggles[cmd["line"]] = list(cmd["at_frames"])

    def stall(self, for_s: float) -> None:
        """The host stops reading for `for_s` seconds (from the next frame): the camera keeps what its own
        buffer holds and drops the rest; FrameID counts the drops, BlockID does not (v5.4 behaviour)."""
        with self.lock:
            exposed = round(for_s * self.fps())
            kept = min(exposed, self.camera_buffer_frames)
            self._drop.update(range(self._next_frame_id + kept, self._next_frame_id + exposed))

    def disconnect(self, for_s: float | None) -> None:
        with self.lock:
            self.removed = True
            self.removed_until = None if for_s is None else time.monotonic() + float(for_s)
            self.gate.close()
        for h in list(self.handlers):
            h.OnCameraDeviceRemoved(self.owner)

    def present(self) -> bool:
        """Visible on the bus (enumerable): connected, or its reconnect delay has passed."""
        with self.lock:
            return (not self.removed) or (self.removed_until is not None and time.monotonic() >= self.removed_until)

    def reconnect(self) -> None:
        """Power-cycle semantics: the camera comes back with its counters restarted."""
        with self.lock:
            if not self.present():
                raise RuntimeException("The device is not connected")
            self.removed = False
            self.removed_until = None
            self.delivered = 0
            self.dropped = 0
            self._next_frame_id = 0
            self._reset_pending = True
            self._t_last = None
            self._t0 = 1_000                # the tick counter restarted with the camera

    # -- frames
    def next_raw(self, timeout_ms: int) -> RawFrame:
        self.poll_control()
        if self.removed:
            raise RuntimeException("The device has been removed from the PC")
        if not self.gate.take(timeout_ms / 1000.0):
            self.poll_control()
            if self.removed:
                raise RuntimeException("The device has been removed from the PC")
            raise TimeoutException(f"no frame within {timeout_ms} ms")
        triggered = self.nodes["TriggerMode"].Value == "On"
        pulse = None
        if triggered:
            self.poll_control()
            if self.external_pulses is None:
                raise TimeoutException("no external trigger pulses")
            rate = float(self.external_pulses["rate_hz"])
            missing = set(self.external_pulses.get("missing", ()))
            scheduled = self.external_pulses.get("faults", {}).get(self.spec.serial, ())
            pauses = self.external_pulses.get("pauses", ())
            while True:
                if self.external_pulses.get("max_pulses") is not None \
                        and self._pulse_index >= int(self.external_pulses["max_pulses"]):
                    raise TimeoutException("pulse train complete")
                slot = self._pulse_slot
                self._pulse_slot += 1
                t = slot / rate
                if any(float(a) <= t < float(b) for a, b in pauses):
                    continue
                pulse = self._pulse_index
                self._pulse_index += 1
                fault = next((f["kind"] for f in scheduled if f["at_pulse"] <= pulse <
                              f["at_pulse"] + f["count"]), None)
                if fault in ("usb_drop", "host_stall"):
                    # A frame existed at the camera, then was lost on the
                    # transport or while the host held its buffer.
                    self._next_frame_id += 1
                    self.dropped += 1
                    if fault == "usb_drop":
                        self.nodes["BsliTransferDroppedBlockCount"]._value += 1
                if pulse not in missing and fault is None:
                    break
        f = self.faults
        with self.lock:
            if f.disconnect_after_frames is not None and not self._disconnect_done \
                    and self.total_delivered >= f.disconnect_after_frames:
                self._disconnect_done = True
                self.disconnect(f.reconnect_after_s)        # RLock: re-entrant
                raise RuntimeException("The device has been removed from the PC")
            if f.host_stall_s_at_frame is not None and not self._stall_done \
                    and self._next_frame_id > f.host_stall_s_at_frame[0]:
                self._stall_done = True
                exposed = round(f.host_stall_s_at_frame[1] * self.fps())
                kept = min(exposed, self.camera_buffer_frames)
                first_dropped = self._next_frame_id + kept
                self._drop.update(range(first_dropped, self._next_frame_id + exposed))
            while self._next_frame_id in self._drop:
                self._drop.discard(self._next_frame_id)
                self._next_frame_id += 1
                self.dropped += 1
                self.nodes["BsliTransferDroppedBlockCount"]._value += 1
            fid = self._next_frame_id
            self._next_frame_id += 1
            # Exact camera time of this frame, rounded once (a per-frame rounded period would add up to a
            # visible error over hours: 1/3 ns per frame at 30 fps and 1 GHz ticks).
            ts = self._t0 + round((slot / float(self.external_pulses["rate_hz"]) if triggered else
                                   fid / self.true_fps()) * self.spec.tick_hz)
            w, h = int(self.nodes["Width"].Value), int(self.nodes["Height"].Value)
            ox, oy = int(self.nodes["OffsetX"].Value), int(self.nodes["OffsetY"].Value)
            full = make_frame(self.spec.seed, fid, self.height_max(), self.width_max())
            arr = np.ascontiguousarray(full[oy:oy + h, ox:ox + w])
            chunks = {}
            for line, at_frames in self.line_toggles.items():
                if fid in at_frames:
                    self._line_bits ^= 1 << max(0, int(line.removeprefix("Line")) - 1)
            if self.nodes["ChunkModeActive"].Value:
                values = {"Timestamp": ts, "FrameID": fid, "ExposureTime": float(self.nodes["ExposureTime"].Value),
                          "Gain": float(self.nodes["Gain"].Value), "PayloadCRC16": 0,
                          "LineStatusAll": self._line_bits, "CounterValue": pulse if triggered else fid}
                for sel in self.chunks_enabled:
                    chunks[CHUNK_NODES[sel]] = values[sel]
            block = self.delivered
            reset = self._reset_pending
            self._reset_pending = False
            self.delivered += 1
            self.total_delivered += 1
            self.stats["Statistic_Total_Buffer_Count"] += 1
        if self.clock == "real":
            # Keep to the schedule, as a camera does: a late wake-up must not delay all later frames as well.
            # After a longer interruption the schedule starts anew instead of delivering a burst.
            now = time.monotonic()
            due = now if self._t_last is None else self._t_last + 1.0 / self.true_fps()
            time.sleep(max(0.0, due - now))
            self._t_last = due if now - due < 0.5 else now
        return RawFrame(arr, fid, block, ts, ox, oy, chunks, reset)
