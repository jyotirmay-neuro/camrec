"""The Basler driver: v5.4's pylon code behind the camrec driver contract (plan §5.2, §5.4).

Behaviour is v5.4's (`CameraWorker._open_camera/_apply_settings/_enable_chunks/_process_result/
_poll_pylon_stats`), with two changes the contract requires:

- every feature test is `IsValid()/IsReadable()/IsWritable()`: pypylon >= 26.6 hands back a
  `PlaceholderParameter` for a missing node instead of raising, so "the attribute exists" proves nothing;
- the hard `CAMERA_MODEL` filter is gone: any Basler camera is listed, and the model descriptor (Task 8)
  decides what it can do.

Every value the camera cannot supply is `None`. Pixels are a zero-copy view of the pylon buffer, valid until
`Frame.release()`, which hands the buffer back to pylon.

`pylon` is injectable: the driver runs unchanged over `camrec.testing.fakepylon` and over pylon's own camera
emulator (`PYLON_CAMEMU=1`).
"""

from __future__ import annotations

import dataclasses
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

from camrec.core.config import CAMERA_COUNTER_POLL_S, PYLON_BUFFER_MAX, PYLON_BUFFER_MIN
from camrec.core.log import log
from camrec.core.pixels import FORMATS, unpack
from camrec.core.pixels import spec as pixel_spec
from camrec.drivers import base

# chunk selector(s) per metadata field, in v5.4's enabling order; the first one the camera lists is used
_SELECTORS: dict[base.MetaField, tuple[str, ...]] = {
    base.MetaField.TIMESTAMP: ("Timestamp",),
    base.MetaField.FRAME_ID: ("FrameID",),
    base.MetaField.EXPOSURE: ("ExposureTime",),
    base.MetaField.GAIN: ("Gain",),
    base.MetaField.CRC: ("PayloadCRC16", "CRCChecksum"),
    base.MetaField.LINE_STATUS: ("LineStatusAll",),
    base.MetaField.COUNTER: ("CounterValue",),
}
_INTERFACE = {"BaslerUsb": "usb3", "BaslerGigE": "gige", "BaslerCamEmu": "emulated", "BaslerCameraLink": "cameralink",
              "BaslerBcon": "bcon"}
_NEUTRAL = (("LUTEnable", False), ("Gamma", 1.0), ("BslBrightness", 0.0), ("BslContrast", 0.0),
            ("BslContrastMode", "Linear"), ("DigitalShift", 0))
_AUTO = ("ExposureAuto", "GainAuto", "BalanceWhiteAuto")
_CAM_COUNTERS = {"dropped": "BsliTransferDroppedBlockCount", "link": "BsliNumUsbLnkErrors",
                 "phy": "BsliNumUsbPhyErrors"}
_STREAM_COUNTERS = {"missed": "Statistic_Missed_Frame_Count", "failed": "Statistic_Failed_Buffer_Count",
                    "resyncs": "Statistic_Resynchronization_Count"}
_SNAPSHOT_NODES = ("DeviceModelName", "DeviceSerialNumber", "DeviceFirmwareVersion", "DeviceUserID",
                   "SensorWidth", "SensorHeight", "Width", "Height", "OffsetX", "OffsetY", "PixelFormat",
                   "BinningSelector", "BinningHorizontal", "BinningVertical", "BinningHorizontalMode",
                   "BinningVerticalMode", "ExposureAuto", "ExposureTime", "GainAuto", "Gain", "BlackLevel",
                   "AcquisitionMode", "AcquisitionFrameRateEnable", "AcquisitionFrameRate", "ResultingFrameRate",
                   "TriggerSelector", "TriggerMode", "TriggerSource", "TriggerActivation", "LUTEnable", "Gamma",
                   "BslBrightness", "BslContrast", "BslContrastMode", "DigitalShift", "ChunkModeActive",
                   "DeviceLinkSpeed", "DeviceLinkThroughputLimitMode", "DeviceLinkThroughputLimit",
                   "BslUSBSpeedMode", "DeviceTemperature", "TimestampTickFrequency", "GevTimestampTickFrequency")


def _import_pylon() -> ModuleType:
    try:
        from pypylon import pylon
    except ImportError as exc:  # the optional extra: pip install camrec[basler]
        from camrec.install_help import BASLER_PACKAGES, pip_install_command

        raise base.DriverError(f"Basler support: pypylon is not installed. Install it with: "
                               f"{pip_install_command(BASLER_PACKAGES)}") from exc
    return pylon


def _sdk_version(pylon: ModuleType) -> str:
    fn = getattr(pylon, "GetPylonVersionString", None)
    if fn is not None:
        try:
            return str(fn())
        except Exception:  # noqa: BLE001
            pass
    return str(getattr(pylon, "__version__", ""))


def _clamp_inc(v: int, mn: int, mx: int, inc: int) -> int:
    v = max(mn, min(mx, int(v)))
    return mn + ((v - mn) // inc) * inc if inc > 1 else v


def _safe(fn: Callable[[], Any], default=None):
    try:
        return fn()
    except Exception:  # noqa: BLE001
        return default


def _chunk(res, attr: str, cast):
    try:
        return cast(getattr(res, attr).Value)
    except Exception:  # noqa: BLE001 - a chunk that was not enabled is simply absent
        return None


# ---------------------------------------------------------------------------- node access

class _Nodes:
    """GenICam node access the way pypylon >= 26.6 needs it: availability from IsValid/IsReadable/IsWritable."""

    def __init__(self, cam):
        self.cam = cam

    def get(self, name: str):
        try:
            node = getattr(self.cam, name)
        except Exception:  # noqa: BLE001 - pypylon < 26.6 raised for a missing node
            return None
        try:
            if hasattr(node, "IsValid") and not node.IsValid():
                return None
        except Exception:  # noqa: BLE001
            return None
        return node

    def readable(self, name: str) -> bool:
        node = self.get(name)
        return node is not None and bool(_safe(node.IsReadable, False))

    def writable(self, name: str) -> bool:
        node = self.get(name)
        return node is not None and bool(_safe(node.IsWritable, False))

    def value(self, name: str, default=None):
        if not self.readable(name):
            return default
        return _safe(lambda: self.get(name).Value, default)

    def set(self, name: str, value) -> tuple[bool, str]:
        node = self.get(name)
        if node is None:
            return False, f"{name}: unavailable"
        if not self.writable(name):
            return False, f"{name}: not writable"
        try:
            node.Value = value
            return True, f"{name}={value}"
        except Exception as exc:  # noqa: BLE001
            return False, f"{name}: {exc}"

    def symbolics(self, name: str) -> list[str]:
        if not self.readable(name):
            return []
        return [str(x) for x in _safe(lambda: self.get(name).Symbolics, [])]

    def limits(self, name: str) -> tuple[float, float] | None:
        if not self.readable(name):
            return None
        node = self.get(name)
        return _safe(lambda: (float(node.Min), float(node.Max)))

    def int_limits(self, name: str) -> tuple[int, int, int] | None:
        lim = self.limits(name)
        if lim is None:
            return None
        inc = _safe(lambda: int(self.get(name).Inc), 1) or 1
        return int(lim[0]), int(lim[1]), inc


# ---------------------------------------------------------------------------- handle

class BaslerHandle:
    def __init__(self, driver: BaslerDriver, device_info, info: base.DeviceInfo):
        self._driver = driver
        self._pylon = driver.pylon
        self.info = info
        self._callbacks: list[Callable[[], None]] = []
        self._removed = threading.Event()
        self._segment = 0
        self._settings: base.ImageSettings | None = None
        self._metadata: set[base.MetaField] = set()
        self._io = base.IoConfig()
        self._grabbing = False
        self._delivered = 0
        self._last_ts: int | None = None
        self._stream_base: dict[str, int] = {}
        self._cam_base: dict[str, int | None] = {}
        self._cam_last: dict[str, int | None] = {}
        self._cam_t = 0.0
        self.cam = None
        self._open(device_info)
        self.caps = self._read_caps()
        self.simulated_clock = bool(getattr(self._pylon, "SIMULATED_CLOCK", False))

    # -- open / close
    def _open(self, device_info) -> None:
        pylon = self._pylon
        cam = pylon.InstantCamera(pylon.TlFactory.GetInstance().CreateDevice(device_info))
        try:
            cam.RegisterConfiguration(self._driver.removal_handler(self._on_removed), pylon.RegistrationMode_Append,
                                      pylon.Cleanup_Delete)
        except Exception as exc:  # noqa: BLE001
            log.warning(f"{self.info.serial}: camera-removal callback registration failed: {exc}")
        cam.Open()
        self.cam = cam
        self.n = _Nodes(cam)
        self._removed.clear()

    def _teardown(self) -> None:
        cam = self.cam
        if cam is None:
            return
        pylon = self._pylon
        for fn in (cam.StopGrabbing, cam.Close,
                   lambda: cam.RegisterConfiguration(None, pylon.RegistrationMode_ReplaceAll, pylon.Cleanup_None),
                   cam.DestroyDevice):
            _safe(fn)
        self._grabbing = False
        self.cam = None

    def _on_removed(self) -> None:
        self._removed.set()
        log.error(f"{self.info.serial}: CAMERA DEVICE REMOVED (disconnect) - pylon removal callback.")
        for cb in list(self._callbacks):
            try:
                cb()
            except Exception as exc:  # noqa: BLE001
                log.error(f"{self.info.serial}: removal callback failed: {exc}")

    def _gone(self) -> bool:
        return self.cam is None or self._removed.is_set() or bool(_safe(self.cam.IsCameraDeviceRemoved, False))

    # -- capabilities (read from the device; never assumed from the model name)
    def _read_caps(self) -> base.Capabilities:
        n = self.n
        sel = set(n.symbolics("ChunkSelector")) if n.writable("ChunkModeActive") else set()
        meta = frozenset(m for m, names in _SELECTORS.items() if any(s in sel for s in names))
        freq = n.value("TimestampTickFrequency") or n.value("GevTimestampTickFrequency")
        if freq:
            tick = float(freq)
        elif self.info.interface == "usb3":
            tick = 1e9                  # USB3 Vision timestamps are in ns (v5.4)
        else:
            tick = None
        bin_lim = n.int_limits("BinningHorizontal")
        incs = tuple((n.int_limits(name) or (0, 0, 1))[2] for name in ("Width", "Height", "OffsetX", "OffsetY"))
        width_max = n.value("SensorWidth") or n.value("WidthMax") or n.value("Width") or 0
        height_max = n.value("SensorHeight") or n.value("HeightMax") or n.value("Height") or 0
        fps = n.limits("AcquisitionFrameRate")
        return base.Capabilities(
            width_max=int(width_max), height_max=int(height_max),
            pixel_formats=tuple(f for f in n.symbolics("PixelFormat") if f in FORMATS),
            binning_factors=tuple(range(bin_lim[0], bin_lim[1] + 1)) if bin_lim else (1,),
            roi_increments=incs, fps_max=fps[1] if fps else None,
            exposure_us_range=n.limits("ExposureTime"), gain_db_range=n.limits("Gain"),
            lines=tuple(n.symbolics("LineSelector")), metadata=meta, tick_hz=tick,
            trigger=n.writable("TriggerMode"))

    # -- configuration (v5.4 `_apply_settings`; the brightness lock is lock_fixed())
    def apply(self, settings: base.ImageSettings) -> base.Applied:
        n = self.n
        warnings: list[str] = []
        if settings.pixel_format in self.caps.pixel_formats:
            n.set("PixelFormat", settings.pixel_format)
        else:
            warnings.append(f"pixel format {settings.pixel_format} not supported")
        for name, val in (("AcquisitionMode", "Continuous"), ("TriggerSelector", "FrameStart"),
                          ("TriggerMode", "Off")):
            n.set(name, val)
        warnings += self._apply_binning(*settings.binning, settings.binning_mode)
        if settings.roi is None:
            self._apply_full_roi()
        else:
            self._apply_roi(*settings.roi)
        if settings.exposure_us is not None:
            n.set("ExposureTime", float(settings.exposure_us))
        if settings.gain_db is not None:
            n.set("Gain", float(settings.gain_db))
        if settings.fps is not None:
            n.set("AcquisitionFrameRateEnable", True)
            n.set("AcquisitionFrameRate", float(settings.fps))
        self._settings = settings
        values = self._read_back()
        exp, gain, fps = values["exposure_us"], values["gain_db"], values["fps"]
        if settings.exposure_us is not None and exp is not None \
                and abs(exp - settings.exposure_us) > max(1.0, 0.002 * settings.exposure_us):
            warnings.append(f"exposure is {exp:.1f} us, not the requested {settings.exposure_us:.1f} us "
                            "(outside the camera's range?)")
        if settings.gain_db is not None and gain is not None and abs(gain - settings.gain_db) > 0.05:
            warnings.append(f"gain is {gain:.2f} dB, not the requested {settings.gain_db:.2f} dB")
        if settings.fps is not None and fps is not None and fps < settings.fps - 0.01:
            warnings.append(f"resulting frame rate {fps:.3f} fps < requested {settings.fps:.3f} "
                            "(exposure too long or ROI too large?)")
        return base.Applied(values=values, warnings=warnings)

    def _read_back(self) -> dict[str, Any]:
        n = self.n

        def num(name, cast=float):
            v = n.value(name)
            return cast(v) if v is not None else None

        fps = num("ResultingFrameRate")
        if fps is None and n.value("AcquisitionFrameRateEnable", True):
            fps = num("AcquisitionFrameRate")
        return {"exposure_us": num("ExposureTime"), "gain_db": num("Gain"), "fps": fps,
                "binning": (num("BinningHorizontal", int) or 1, num("BinningVertical", int) or 1),
                "roi": (num("OffsetX", int) or 0, num("OffsetY", int) or 0, num("Width", int), num("Height", int)),
                "pixel_format": str(n.value("PixelFormat", ""))}

    def _apply_binning(self, h: int, v: int, mode: str) -> list[str]:
        """Binning in the camera FPGA (Region1); the in-sensor stage is reset to 1x1 so settings left behind
        by pylon Viewer cannot stack on top (v5.4)."""
        n = self.n
        h, v = int(h), int(v)
        if not n.readable("BinningHorizontal"):
            return [] if (h, v) == (1, 1) else [f"binning {h}x{v} not supported by this camera"]
        sels = n.symbolics("BinningSelector")
        if n.writable("BinningSelector"):
            for sel in ("Sensor", "Region1"):
                if sel in sels:
                    n.set("BinningSelector", sel)
                    n.set("BinningHorizontal", 1)
                    n.set("BinningVertical", 1)
            if "Region1" in sels:
                n.set("BinningSelector", "Region1")
        n.set("BinningHorizontal", h)
        n.set("BinningVertical", v)
        if h > 1 or v > 1:
            for name in ("BinningHorizontalMode", "BinningVerticalMode"):
                if mode in n.symbolics(name):
                    n.set(name, mode)
        got = (int(n.value("BinningHorizontal", 1)), int(n.value("BinningVertical", 1)))
        return [] if got == (h, v) else [f"camera kept binning {got[0]}x{got[1]} (asked {h}x{v})"]

    def _apply_full_roi(self) -> None:
        n = self.n
        n.set("OffsetX", 0)
        n.set("OffsetY", 0)
        for name in ("Width", "Height"):
            lim = n.int_limits(name)
            if lim is not None:
                n.set(name, lim[1])

    def _apply_roi(self, x: int, y: int, w: int, h: int) -> None:
        """Offsets to 0 first (Width/Height limits depend on them), then size, then offsets clamped against the
        limits for the new size (v5.4)."""
        n = self.n
        n.set("OffsetX", 0)
        n.set("OffsetY", 0)
        for name, val in (("Width", w), ("Height", h), ("OffsetX", x), ("OffsetY", y)):
            lim = n.int_limits(name)
            n.set(name, _clamp_inc(val, *lim) if lim else int(val))

    def lock_fixed(self) -> list[str]:
        """Auto exposure/gain/white balance off, LUT/gamma/contrast/shift neutral, then read back. Returns what
        the camera did not accept (v5.4 `_neutral_processing` + `_verify_fixed_settings`)."""
        n = self.n
        for name in _AUTO:
            n.set(name, "Off")
        changed = []
        for name, neutral in _NEUTRAL:
            before = n.value(name)
            if before is None or before == neutral:
                continue
            ok, msg = n.set(name, neutral)
            changed.append(f"{name}: {before} -> {neutral}" + ("" if ok else f" (FAILED: {msg})"))
        if changed:
            log.info(f"{self.info.serial}: image processing set to neutral (raw sensor values): " + "; ".join(changed))
        bad = []
        for name in _AUTO:
            v = n.value(name)
            if v is not None and str(v) != "Off":
                bad.append(f"{name} = {v}")
        if n.value("LUTEnable") is True:
            bad.append("LUTEnable = True")
        g = n.value("Gamma")
        if g is not None and abs(float(g) - 1.0) > 1e-3:
            bad.append(f"Gamma = {g}")
        for name in ("BslContrast", "BslBrightness"):
            v = n.value(name)
            if v is not None and abs(float(v)) > 1e-6:
                bad.append(f"{name} = {v}")
        d = n.value("DigitalShift")
        if d is not None and int(d) != 0:
            bad.append(f"DigitalShift = {d}")
        return bad

    def configure_io(self, io: base.IoConfig) -> base.Applied:
        """Set frame-start trigger and assigned lines, checking the camera's read-back."""
        n = self.n
        if io.clock != "free-run" and "trigger_in" not in io.roles:
            raise base.DriverError("trigger_in line is required for an external clock")
        for role, line in io.roles.items():
            if not n.set("LineSelector", line)[0] or n.value("LineSelector") != line:
                raise base.DriverError(f"{line}: LineSelector was not accepted")
            direction = "Input" if role.endswith("_in") else "Output"
            if n.writable("LineMode"):
                n.set("LineMode", direction)
                if n.value("LineMode") != direction:
                    raise base.DriverError(f"{line}: {direction} mode was not accepted")
            if role == "exposure_out":
                if not n.set("LineSource", "ExposureActive")[0] or n.value("LineSource") != "ExposureActive":
                    raise base.DriverError(f"{line}: ExposureActive output was not accepted")
        if io.clock == "free-run":
            if n.writable("TriggerMode"):
                n.set("TriggerSelector", "FrameStart")
                n.set("TriggerMode", "Off")
                if n.value("TriggerMode") != "Off":
                    raise base.DriverError("FrameStart TriggerMode stayed On")
        else:
            for key, value in (("ExposureMode", "Timed"), ("TriggerSelector", "FrameStart"),
                               ("TriggerActivation", "RisingEdge"),
                               ("TriggerSource", io.roles["trigger_in"]), ("TriggerMode", "On")):
                if not n.set(key, value)[0] or n.value(key) != value:
                    raise base.DriverError(f"{key}={value} was not accepted")
        self._io = io
        return base.Applied({"trigger_mode": n.value("TriggerMode"), "trigger_source": n.value("TriggerSource")})

    def enable_metadata(self, want: set[base.MetaField]) -> set[base.MetaField]:
        n = self.n
        want = set(want) & set(self.caps.metadata)
        self._metadata = set()
        if not n.writable("ChunkModeActive"):
            if want:
                log.warning(f"{self.info.serial}: chunk mode unavailable: per-frame camera metadata limited to "
                            "BlockID/TimeStamp.")
            return set()
        ok, msg = n.set("ChunkModeActive", bool(want))
        if not ok:
            log.warning(f"{self.info.serial}: ChunkModeActive: {msg}")
            return set()
        avail = n.symbolics("ChunkSelector")
        enabled: set[base.MetaField] = set()
        for field, names in _SELECTORS.items():
            sel = next((s for s in names if s in avail), None)
            if sel is None:
                continue
            on = field in want
            if n.set("ChunkSelector", sel)[0] and n.set("ChunkEnable", on)[0] and on \
                    and bool(n.value("ChunkEnable", False)):
                enabled.add(field)
        log.info(f"{self.info.serial}: chunks enabled: " + (", ".join(sorted(f.value for f in enabled)) or "none"))
        self._metadata = enabled
        return enabled

    # -- acquisition
    def start(self, buffers_bytes: int) -> None:
        if self._gone():
            raise base.DeviceLost(f"{self.info.serial} is not connected")
        w, h = int(self.n.value("Width", 1)), int(self.n.value("Height", 1))
        nbuf = max(PYLON_BUFFER_MIN, min(PYLON_BUFFER_MAX, int(buffers_bytes) // max(1, w * h)))
        try:
            self.cam.MaxNumBuffer.Value = nbuf
        except Exception as exc:  # noqa: BLE001
            log.warning(f"{self.info.serial}: MaxNumBuffer could not be set: {exc}")
        self._delivered = 0
        self._stream_base = {k: v for k, v in self._stream_counters().items() if v is not None}
        self._cam_base = {k: self._cam_counter(k) for k in _CAM_COUNTERS}
        self._cam_last = dict(self._cam_base)
        self._cam_t = time.monotonic()
        self.cam.StartGrabbing(self._pylon.GrabStrategy_OneByOne)
        self._grabbing = True

    def retrieve(self, timeout_s: float) -> base.Frame | base.Timeout | base.GrabFailed:
        cam = self.cam
        if cam is None or not self._grabbing:
            raise base.DriverError("retrieve() before start()")
        pylon = self._pylon
        t0 = time.monotonic()
        try:
            res = cam.RetrieveResult(max(1, int(timeout_s * 1000)), pylon.TimeoutHandling_ThrowException)
        except pylon.TimeoutException:
            if self._gone():
                self._grabbing = False
                raise base.DeviceLost(f"{self.info.serial}: camera device removed") from None
            return base.Timeout(time.monotonic() - t0)
        except Exception as exc:
            if self._gone():
                self._grabbing = False
                raise base.DeviceLost(f"{self.info.serial}: camera device removed ({exc})") from exc
            if not _safe(cam.IsGrabbing, False):
                self._grabbing = False
                raise base.DeviceLost(f"{self.info.serial}: camera stopped grabbing: {exc}") from exc
            raise
        if res is None or not _safe(res.IsValid, True):
            # StopGrabbing hands back an empty result; it is not a frame.
            if res is not None:
                _safe(res.Release)
            return base.Timeout(time.monotonic() - t0)
        if not res.GrabSucceeded():
            reason = f"{_safe(lambda: res.ErrorCode, '?')} {_safe(lambda: res.ErrorDescription, '')}".strip()
            failed = base.GrabFailed(reason=reason, block_id=_safe(lambda: int(res.BlockID)))
            _safe(res.Release)
            return failed
        try:
            return self._frame(res)
        except Exception:
            _safe(res.Release)
            raise

    def _frame(self, res) -> base.Frame:
        ts = _chunk(res, "ChunkTimestamp", int)
        if ts is None:
            ts = _safe(lambda: int(res.TimeStamp))
        crc_ok = None
        if base.MetaField.CRC in self._metadata:
            crc_ok = _safe(lambda: bool(res.CheckCRC()) if res.HasCRC() else None)
        fmt = str(self.n.value("PixelFormat", "Mono8"))
        meta = base.FrameMeta(
            frame_id=_chunk(res, "ChunkFrameID", int), block_id=_safe(lambda: int(res.BlockID)),
            camera_ts_ticks=ts, tick_hz=self.caps.tick_hz,
            exposure_us=_chunk(res, "ChunkExposureTime", float), gain_db=_chunk(res, "ChunkGain", float),
            line_status=_chunk(res, "ChunkLineStatusAll", int), trigger_counter=_chunk(res, "ChunkCounterValue", int),
            crc_ok=crc_ok, width=int(res.Width), height=int(res.Height),
            offset_x=_safe(lambda: int(res.OffsetX), 0), offset_y=_safe(lambda: int(res.OffsetY), 0),
            pixel_format=fmt, significant_bits=pixel_spec(fmt).significant_bits, segment=self._segment,
            tick_reset=self._delivered == 0 and self._segment > 0 and ts is not None
            and self._last_ts is not None and ts < self._last_ts)
        if ts is not None:
            self._last_ts = ts
        layout = pixel_spec(fmt)
        if layout.packed:
            # pypylon's default packed accessor may unpack into a temporary copy.
            # Request the wire bytes explicitly so the PFNC and legacy GigE
            # layouts are decoded by the same code as the fake/GenTL routes.
            with res.GetArrayZeroCopy(raw=True) as raw:
                arr = unpack(raw, fmt, meta.width, meta.height)
                del raw  # pypylon requires the buffer view to die before context exit
            res.Release()
            self._delivered += 1
            return base.Frame(arr, meta)
        ctx = res.GetArrayZeroCopy()
        arr = ctx.__enter__()
        if arr.shape != layout.shape(meta.width, meta.height) or arr.dtype != layout.dtype:
            del arr
            ctx.__exit__(None, None, None)
            raise base.DriverError(f"{self.info.serial}: {fmt} payload shape or dtype is invalid")
        self._delivered += 1
        serial = self.info.serial

        def release():
            try:
                ctx.__exit__(None, None, None)      # pypylon checks that no view of the buffer survives
            except Exception as exc:  # noqa: BLE001
                log.error(f"{serial}: pylon buffer released while a view of it was still referenced: {exc}")
            finally:
                _safe(res.Release)

        frame = base.Frame(arr, meta, on_release=release)
        del arr
        return frame

    def _stream_counters(self) -> dict[str, int | None]:
        sg = _safe(self.cam.GetStreamGrabberNodeMap) if self.cam is not None else None
        out: dict[str, int | None] = dict.fromkeys(_STREAM_COUNTERS)
        if sg is None:
            return out
        for key, name in _STREAM_COUNTERS.items():
            node = _safe(lambda name=name: sg.GetNode(name))
            if node is None or (hasattr(node, "IsValid") and not _safe(node.IsValid, False)):
                continue
            out[key] = _safe(lambda node=node: int(node.GetValue()))
        return out

    def _cam_counter(self, key: str) -> int | None:
        v = self.n.value(_CAM_COUNTERS[key])
        return int(v) if v is not None else None

    def stats(self) -> base.TransportStats:
        """Counters since start(). Stream-grabber statistics are read on every call; the camera's own counters
        (a USB register read each) at most every CAMERA_COUNTER_POLL_S, as in v5.4."""
        if self.cam is None:
            return base.TransportStats(delivered=self._delivered)
        rel = {k: (v - self._stream_base.get(k, 0)) if v is not None else None
               for k, v in self._stream_counters().items()}
        if time.monotonic() - self._cam_t >= CAMERA_COUNTER_POLL_S:
            self._cam_t = time.monotonic()
            self._cam_last = {k: self._cam_counter(k) for k in _CAM_COUNTERS}

        def cam(key):
            v, b = self._cam_last.get(key), self._cam_base.get(key)
            return None if v is None or b is None else max(0, v - b)

        return base.TransportStats(delivered=self._delivered, failed_buffers=rel["failed"], missed=rel["missed"],
                                   resyncs=rel["resyncs"], camera_dropped=cam("dropped"), link_errors=cam("link"),
                                   phy_errors=cam("phy"))

    def stop(self) -> None:
        self._grabbing = False
        if self.cam is not None:
            _safe(self.cam.StopGrabbing)

    def reopen(self) -> base.Applied:
        """Tear the camera down and open it again by serial (v5.4 reconnect); a new segment starts."""
        self._teardown()
        dev = self._driver.find(self.info.serial)
        if dev is None:
            raise base.DeviceLost(f"{self.info.serial} is still disconnected")
        try:
            self._open(dev)
        except Exception as exc:
            self._teardown()
            raise base.DeviceLost(f"{self.info.serial}: reopen failed: {exc}") from exc
        self._segment += 1
        self._delivered = 0
        self.lock_fixed()
        applied = self.apply(self._settings or base.ImageSettings())
        self.configure_io(self._io)
        self.enable_metadata(set(self._metadata))
        return applied

    # -- inspection
    def snapshot_config(self, path: Path) -> None:
        """Key node values as JSON at `path`; with real pylon also the full feature set as `<path>.pfs`."""
        path = Path(path)
        values = {}
        for name in _SNAPSHOT_NODES:
            v = self.n.value(name)
            if v is not None:
                values[name] = v
        path.write_text(json.dumps({"route": "pylon", "nodes": values}, indent=1, default=str), encoding="utf-8")
        persistence = getattr(self._pylon, "FeaturePersistence", None)
        if persistence is not None and self.cam is not None:
            try:
                persistence.Save(str(path.with_suffix(".pfs")), self.cam.GetNodeMap())
            except Exception as exc:  # noqa: BLE001
                log.warning(f"{self.info.serial}: .pfs snapshot failed: {exc}")

    def raw_node(self, name: str) -> base.RawNode | None:
        if not self.n.readable(name):
            return None
        node = self.n.get(name)
        lim = self.n.limits(name)
        return base.RawNode(name=name, value=self.n.value(name), writable=self.n.writable(name),
                            entries=tuple(self.n.symbolics(name)),
                            min=lim[0] if lim else None, max=lim[1] if lim else None,
                            inc=_safe(lambda: node.Inc))

    def write_raw_node(self, name: str, value) -> base.RawNode:
        before = self.raw_node(name)
        if before is None or not before.writable:
            raise base.DriverError(f"{name}: unavailable or not writable")
        ok, why = self.n.set(name, value)
        if not ok:
            raise base.DriverError(why)
        after = self.raw_node(name)
        if after is None or after.value != value:
            raise base.DriverError(f"{name}: read-back did not match {value!r}")
        return after

    def on_removed(self, callback: Callable[[], None]) -> None:
        self._callbacks.append(callback)

    def close(self) -> None:
        self._callbacks.clear()
        self._teardown()


# ---------------------------------------------------------------------------- driver

class BaslerDriver:
    name = "basler"
    route = "pylon"

    def __init__(self, pylon: ModuleType | None = None):
        self.pylon = pylon if pylon is not None else _import_pylon()
        self.sdk_version = _sdk_version(self.pylon)
        handler_base = getattr(self.pylon, "ConfigurationEventHandler", object)

        class _Removal(handler_base):
            def __init__(self, callback):
                super().__init__()
                self.callback = callback

            def OnCameraDeviceRemoved(self, camera):  # noqa: N802 - pylon naming
                self.callback()

        self._removal_cls = _Removal

    def removal_handler(self, callback: Callable[[], None]):
        return self._removal_cls(callback)

    def _devices(self) -> list:
        devs = self.pylon.TlFactory.GetInstance().EnumerateDevices()
        return [d for d in devs if str(_safe(d.GetVendorName, "Basler")).lower().startswith("basler")]

    def find(self, serial: str):
        return next((d for d in self._devices() if str(d.GetSerialNumber()) == serial), None)

    def _info(self, d) -> base.DeviceInfo:
        cls = str(_safe(d.GetDeviceClass, ""))
        return base.DeviceInfo(vendor="basler", model=str(d.GetModelName()), serial=str(d.GetSerialNumber()),
                               interface=_INTERFACE.get(cls, cls.removeprefix("Basler").lower() or "unknown"),
                               user_id=str(_safe(d.GetUserDefinedName, "") or ""), route=self.route,
                               sdk_version=self.sdk_version)

    def enumerate(self) -> list[base.DeviceInfo]:
        return [self._info(d) for d in self._devices()]

    def open(self, serial: str) -> BaslerHandle:
        d = self.find(serial)
        if d is None:
            raise base.DeviceNotFound(f"no Basler camera with serial {serial!r}")
        info = self._info(d)
        try:
            handle = BaslerHandle(self, d, info)
        except base.DriverError:
            raise
        except Exception as exc:
            raise base.DriverError(f"{serial}: could not open the camera: {exc}") from exc
        fw = handle.n.value("DeviceFirmwareVersion")
        scan = str(handle.n.value("DeviceScanType", "Areascan")).lower()
        handle.info = dataclasses.replace(info, firmware=str(fw or ""), scan_type=scan)
        return handle
