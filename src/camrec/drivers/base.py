"""The camera driver contract: vendor frontends -> vendor-free backend (plan §5.2).

A *driver* (one per route: basler/pylon, genicam/GenTL, flir/PySpin, fake) enumerates devices and opens a
*handle* per camera. The backend only ever sees the types in this module:

- every value is in SI-style units (µs, dB, Hz) and every unsupported field is ``None`` — never a guess;
- capabilities are read from the device, never assumed from the model name;
- ``Frame.pixels`` is valid only until ``Frame.release()``; the backend copies it into its own pool and
  releases it before the next ``retrieve()``, so no SDK buffer outlives one acquisition-loop iteration;
- a (re)open starts a new *segment*; ``tick_reset`` says the camera's tick counter restarted.
"""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import numpy as np


class DriverError(Exception):
    """Base class for driver errors."""


class DeviceNotFound(DriverError):
    pass


class DeviceLost(DriverError):
    """The camera disappeared (unplugged, USB reset). Reopen it with ``CameraHandle.reopen()``."""


class ReleasedFrameError(DriverError):
    """``Frame.pixels`` was used after ``Frame.release()``."""


class MetaField(str, enum.Enum):
    TIMESTAMP = "timestamp"
    FRAME_ID = "frame_id"
    EXPOSURE = "exposure"
    GAIN = "gain"
    CRC = "crc"
    LINE_STATUS = "line_status"
    COUNTER = "counter"


@dataclass(frozen=True)
class DeviceInfo:
    vendor: str                     # normalised: "basler", "flir", ...
    model: str
    serial: str
    interface: str = "usb3"         # usb3 | gige | cxp | bcon | cameralink | ...
    firmware: str = ""
    user_id: str = ""
    scan_type: str = "areascan"     # areascan | linescan
    multipart: bool = False         # 3D/ToF multi-part output
    route: str = ""                 # driver route that sees it: pylon | gentl | pyspin | fake
    sdk_version: str = ""


@dataclass(frozen=True)
class Capabilities:
    width_max: int
    height_max: int
    pixel_formats: tuple[str, ...]
    binning_factors: tuple[int, ...] = (1,)
    roi_increments: tuple[int, int, int, int] = (1, 1, 1, 1)     # width, height, offset x, offset y
    fps_max: float | None = None
    exposure_us_range: tuple[float, float] | None = None
    gain_db_range: tuple[float, float] | None = None
    lines: tuple[str, ...] = ()
    metadata: frozenset[MetaField] = frozenset()
    tick_hz: float | None = None
    trigger: bool = False
    buffered: bool = False          # the camera keeps frames until they arrive: see BufferedHandle


@dataclass
class ImageSettings:
    exposure_us: float | None = None
    gain_db: float | None = None
    fps: float | None = None
    binning: tuple[int, int] = (1, 1)
    binning_mode: str = "Average"
    roi: tuple[int, int, int, int] | None = None      # x, y, w, h in sensor pixels at the given binning
    pixel_format: str = "Mono8"
    stream_format: str | None = None                  # network cameras: how frames travel (None = the default)
    stream_quality: int | None = None
    ttl_start: bool = False                           # buffered cameras: their own TTL line starts and stops recording
    pre_trigger_s: float = 0.0                        # with ttl_start: also keep this much from before the start


@dataclass(frozen=True)
class IoConfig:
    """Validated camera line roles and the source of frame-start triggers."""

    roles: dict[str, str] = field(default_factory=dict)
    clock: str = "free-run"


@dataclass
class Applied:
    """What the camera actually holds after a write: always read back, never echoed."""

    values: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


@dataclass
class FrameMeta:
    frame_id: int | None
    block_id: int | None
    camera_ts_ticks: int | None
    tick_hz: float | None
    exposure_us: float | None
    gain_db: float | None
    line_status: int | None
    trigger_counter: int | None
    crc_ok: bool | None
    width: int
    height: int
    offset_x: int
    offset_y: int
    pixel_format: str
    significant_bits: int
    segment: int
    tick_reset: bool
    host_ns_at_retrieve: int | None = None      # filled by the backend right after retrieve() returns
    host_ns_at_capture: int | None = None       # buffered cameras: when it was taken, on the host_ns() clock


class Frame:
    """A delivered frame. ``pixels`` is a zero-copy view, valid only until ``release()``."""

    def __init__(self, pixels: np.ndarray, meta: FrameMeta, on_release: Callable[[], None] | None = None):
        self._pixels: np.ndarray | None = pixels
        self.meta = meta
        self._on_release = on_release

    @property
    def pixels(self) -> np.ndarray:
        if self._pixels is None:
            raise ReleasedFrameError("Frame.pixels used after release()")
        return self._pixels

    @property
    def released(self) -> bool:
        return self._pixels is None

    def release(self) -> None:
        if self._pixels is None:
            return
        self._pixels = None
        if self._on_release is not None:
            self._on_release()


@dataclass(frozen=True)
class Timeout:
    waited_s: float


@dataclass(frozen=True)
class GrabFailed:
    reason: str
    block_id: int | None = None


@dataclass(frozen=True)
class EndOfStream:
    """A buffered camera has delivered its last frame, after `finish()` or because it ended the stream itself."""

    reason: str
    requested: bool = True              # False: the camera ended the stream on its own
    trailing_missing: int = 0           # frames the camera dropped after the last one it delivered


@dataclass(frozen=True)
class FlowState:
    """What a buffered camera is doing when no frame arrives.

    `state`: live | waiting (for a trigger or start pulse) | link_down | catching_up | ended"""

    state: str
    pending: int = 0                    # frames taken but not delivered yet, as far as known
    link_down_s: float = 0.0
    buffer_fill: float = 0.0            # share of the camera's buffer in use


@dataclass
class TransportStats:
    """Normalised loss and link counters since start(); None = the device/route cannot say."""

    delivered: int = 0
    failed_buffers: int | None = None
    missed: int | None = None
    resyncs: int | None = None
    camera_dropped: int | None = None
    link_errors: int | None = None
    phy_errors: int | None = None


@dataclass(frozen=True)
class RawNode:
    name: str
    value: Any
    writable: bool
    entries: tuple[str, ...] = ()       # enumeration entries the camera offers (empty for non-enums)
    min: float | None = None
    max: float | None = None
    inc: float | None = None


@runtime_checkable
class CameraHandle(Protocol):
    info: DeviceInfo
    caps: Capabilities

    def apply(self, settings: ImageSettings) -> Applied: ...
    def lock_fixed(self) -> list[str]: ...
    def configure_io(self, io: IoConfig) -> Applied: ...
    def enable_metadata(self, want: set[MetaField]) -> set[MetaField]: ...
    def start(self, buffers_bytes: int) -> None: ...
    def retrieve(self, timeout_s: float) -> Frame | Timeout | GrabFailed | EndOfStream: ...
    def stats(self) -> TransportStats: ...
    def stop(self) -> None: ...
    def reopen(self) -> Applied: ...
    def snapshot_config(self, path: Path) -> None: ...
    def raw_node(self, name: str) -> RawNode | None: ...
    def write_raw_node(self, name: str, value: Any) -> RawNode: ...
    def on_removed(self, callback: Callable[[], None]) -> None: ...
    def close(self) -> None: ...


@runtime_checkable
class BufferedHandle(Protocol):
    """What a handle offers in addition when `caps.buffered` is set.

    Such a camera keeps every frame until it has been released here, so frames can arrive late without being lost:
    a silent link is not a lost camera, and stopping means "take no more", not "forget the rest"."""

    def flow(self) -> FlowState: ...
    def finish(self) -> None:
        """Take no more frames from this moment on. `retrieve` delivers the ones taken before, then EndOfStream."""
    def start_preview(self) -> None:
        """Like start(), but `retrieve` always returns the newest frame."""


@runtime_checkable
class CameraDriver(Protocol):
    name: str
    route: str

    def enumerate(self) -> list[DeviceInfo]: ...
    def open(self, serial: str) -> CameraHandle: ...
