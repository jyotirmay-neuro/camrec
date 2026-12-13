"""Frame packets, writer events and statistics records (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from camrec.core.config import CODECS, DEFAULT_CODEC

# ---------------------------------------------------------------------------
# Frame / status objects
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class FramePacket:
    slot: int | None             # RAM-pool slot (recording) or None (owned copy)
    array: np.ndarray
    received_index: int
    block_id: int | None
    frame_id: int | None
    camera_timestamp_ticks: int | None
    camera_timestamp_s: float | None
    system_time_ns: int
    monotonic_ns: int
    exposure_us: float | None
    gain_db: float | None
    crc_ok: bool | None
    width: int
    height: int
    offset_x: int
    offset_y: int
    pixel_format: str
    illum_state: str = ""
    pulse_index: int | None = None       # camrec: trigger pulse that made this frame (plan §6.5)
    line_status: int | None = None       # camrec: camera-latched I/O line bits (LineStatusAll)


@dataclass(slots=True)
class EventItem:
    kind: str
    detail: str = ""
    count: int = 1
    system_time_ns: int = field(default_factory=time.time_ns)


@dataclass(slots=True)
class SegmentBreak:
    reason: str


_END = object()


@dataclass
class AcqStats:
    acquired: int = 0
    gaps: int = 0                    # frames missing (camera FrameID jumps), all causes
    camera_drops: int = 0            # ...of which dropped INSIDE the camera (BlockID continuous)
    transport_drops: int = 0         # ...of which lost on the USB link / in pylon (BlockID jump)
    cam_reported_drops: int = 0      # camera's own dropped-block counter (cross-check)
    usb_link_errors: int = 0         # camera USB error counters (cable / port quality)
    usb_phy_errors: int = 0
    grab_failures: int = 0
    crc_errors: int = 0
    timeouts: int = 0
    acquisition_errors: int = 0
    pylon_missed: int = 0
    pylon_failed_buffers: int = 0
    pool_waits: int = 0
    pool_wait_max_s: float = 0.0
    actual_fps: float = 0.0
    disconnects: int = 0
    reconnects: int = 0
    frame_grab_requests: int = 0
    frame_grab_completed: int = 0
    last_block_id: int | None = None
    last_exposure_us: float | None = None    # as stamped by the camera on the last frame
    last_gain_db: float | None = None
    param_changes: int = 0                   # exposure/gain changed although nobody changed them
    missed_triggers: int = 0                 # pulse counter gaps in triggered mode


@dataclass
class RecStats:
    recorded: int = 0
    bytes_written: int = 0
    writer_fps: float = 0.0
    write_retries: int = 0
    chunks_closed: int = 0
    gaps_in_recording: int = 0
    lost_unwritable: int = 0
    disk_free: int | None = None


@dataclass
class EncStats:
    verified_chunks: int = 0
    video_errors: int = 0
    raw_deleted: int = 0
    raw_retained_corrupt: int = 0
    encoded_bytes: int = 0
    ratios: dict = field(default_factory=dict)     # codec -> measured size / RAW size
    last_encode_fps: float = 0.0
    joined_sessions: int = 0
    join_errors: int = 0
    state: str = "idle"
    current: str = ""

    def ratio(self, codec: str) -> float | None:
        return self.ratios.get(codec)


def est_ratio(codec: str, stats: EncStats | None = None) -> float:
    """Finished-video size / RAW size: measured if a chunk of this codec was
    verified in this run, else the codec's estimate."""
    r = stats.ratio(codec) if stats is not None else None
    return r or CODECS.get(codec, CODECS[DEFAULT_CODEC])["est_ratio"]
