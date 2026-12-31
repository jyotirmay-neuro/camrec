"""One description of every setting (plan §8.2). It drives the Advanced panel, profile validation,
`camrec settings --list` and what is written to session.json. Defaults come from `camrec.core.config`,
so each value is defined in exactly one place.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from camrec.core import config as c
from camrec.errors import DurationTooLong, ProfileError

TYPES = ("int", "float", "str", "enum", "bool", "duration", "path", "roi")
MAX_DURATION = timedelta(hours=24)
MIN_DURATION = timedelta(seconds=1)
_DURATION_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})$")


@dataclass(frozen=True)
class Setting:
    name: str
    type: str
    default: Any
    help: str
    unit: str = ""
    min: Any = None
    max: Any = None
    choices: tuple[str, ...] | None = None
    scope: str = "app"              # app | session | camera
    advanced: bool = True
    restart: bool = False           # needs a program restart to take effect

    def to_dict(self) -> dict:
        return {"name": self.name, "type": self.type, "unit": self.unit, "default": self.default, "min": self.min,
                "max": self.max, "choices": list(self.choices) if self.choices else None, "scope": self.scope,
                "advanced": self.advanced, "restart": self.restart, "help": self.help}


def _s(*args, **kw) -> Setting:
    return Setting(*args, **kw)


SETTINGS: tuple[Setting, ...] = (
    # -- camera (per camera; shown in Setup, not Advanced)
    _s("exposure_us", "float", c.DEFAULT_EXPOSURE_US, "Exposure time per frame.", "us", 1.0, 10_000_000.0,
       scope="camera", advanced=False),
    _s("gain_db", "float", c.DEFAULT_GAIN_DB, "Analog gain. Prefer more light over more gain.", "dB", 0.0, 48.0,
       scope="camera", advanced=False),
    _s("fps", "float", c.DEFAULT_FPS, "Frame rate in free-run mode.", "Hz", 0.1, 1000.0, scope="camera",
       advanced=False),
    _s("binning", "int", c.DEFAULT_BINNING, "In-camera binning factor (1 = full resolution).", "", 1, 4,
       scope="camera", advanced=False),
    _s("binning_mode", "enum", c.DEFAULT_BINNING_MODE, "How binned pixels are combined.",
       choices=("Average", "Sum"), scope="camera"),
    _s("roi", "roi", None, "Region of interest x, y, width, height in camera pixels; empty = full sensor.",
       "px", scope="camera", advanced=False),
    _s("stream_format", "enum", "lossless", "Network cameras: how frames travel. raw and lossless keep every pixel "
       "exactly; mjpeg and h264 need far less network speed but change the image before it is recorded.",
       choices=("raw", "lossless", "mjpeg", "h264"), scope="camera", advanced=False),
    _s("stream_quality", "int", 0, "Network cameras: JPEG quality (1-100, higher is better) or H.264 quantiser "
       "(1-51, lower is better); 0 = the camera's default.", "", 0, 100, scope="camera"),
    _s("ttl_start", "bool", False, "PiOpsin cameras: Record arms the camera; the TTL line set to start-stop on the "
       "camera starts and stops the recording.", scope="camera"),
    _s("pre_trigger_s", "float", 0.0, "With ttl_start: also record this long before the start signal.", "s", 0.0, 10.0,
       scope="camera"),
    _s("duration", "duration", c.DEFAULT_MAX_DURATION,
       "Recording length: 'free' (until STOP) or HH:MM:SS from 00:00:01 to 24:00:00.", "", "00:00:01", "24:00:00",
       scope="camera", advanced=False),
    _s("clock", "enum", "free-run", "What times the frames: the camera itself or an external pulse source.",
       choices=("free-run", "external"), scope="camera", advanced=False),
    _s("rotate_every", "str", "off", "Start a new file every N hours ('6h') or at a time ('at 07:00'); 'off' = one file.",
       scope="camera"),
    # -- session
    _s("output_dir", "path", "", "Folder where sessions are written; empty = Documents/Camrec in the user's home folder.",
       scope="session", advanced=False),
    _s("codec", "enum", c.DEFAULT_CODEC, "Video format: H265 (small), H264 (plays everywhere), FFV1 (bit-exact).",
       choices=("H265", "H264", "FFV1"), scope="session", advanced=False),
    _s("encoder", "enum", c.DEFAULT_ENCODER_CHOICE, "Who encodes: auto, CPU only, or GPU if it passed its check.",
       choices=("auto", "cpu", "gpu", "fakegpu"), scope="session"),
    _s("chunk_minutes", "float", c.DEFAULT_CHUNK_MINUTES, "Length of each RAW chunk before it is encoded.", "min",
       c.MIN_CHUNK_MINUTES, c.MAX_CHUNK_MINUTES, scope="session"),
    _s("ram_buffer_bytes", "int", 0, "RAM buffer per recording; 0 = automatic (min(1 GiB, 25 % of free RAM)).",
       "bytes", 0, 64 * 1024 ** 3, scope="session"),
    # -- encoding and verification (app)
    _s("h265_crf", "int", c.H265_CRF, "H.265 constant quality: lower = closer to RAW and bigger.", "", 0, 51),
    _s("h264_crf", "int", c.H264_CRF, "H.264 constant quality: lower = closer to RAW and bigger.", "", 0, 51),
    _s("gop_frames", "int", c.GOP_FRAMES, "Keyframe interval (exact seeking granularity).", "frames", 1, 10_000),
    _s("default_preset", "enum", c.DEFAULT_PRESET, "Encoder preset until this PC's speed has been measured.",
       choices=c.LOSSY_PRESETS),
    _s("preset_speed_margin", "float", c.PRESET_SPEED_MARGIN,
       "Encode + check must run this many times faster than the camera.", "x", 1.0, 10.0),
    _s("min_frame_psnr_db", "float", c.MIN_FRAME_PSNR_DB, "A lossy chunk with any frame below this PSNR is rejected.",
       "dB", 10.0, 100.0),
    _s("max_mean_bias", "float", c.MAX_MEAN_BIAS, "A lossy chunk with a larger mean brightness bias is rejected.",
       "grey levels", 0.0, 255.0),
    _s("encode_max_attempts", "int", c.ENCODE_MAX_ATTEMPTS, "Encode attempts per chunk before the RAW is kept.",
       "", 1, 10),
    _s("encode_retry_delay_s", "float", c.ENCODE_RETRY_DELAY_S, "Wait between encode attempts.", "s", 0.0, 3600.0),
    _s("encoder_suspend_pool_fraction", "float", c.ENCODER_SUSPEND_POOL_FRACTION,
       "Pause encoding when the RAM buffer is this full (the RAW writer needs the disk).", "", 0.0, 1.0),
    _s("encoder_resume_pool_fraction", "float", c.ENCODER_RESUME_POOL_FRACTION,
       "Resume encoding when the RAM buffer has drained to this.", "", 0.0, 1.0),
    _s("gpu_probe_timeout_s", "float", float(c.GPU_PROBE_TIMEOUT_S), "Time limit for each GPU encoder self-test.",
       "s", 5.0, 600.0),
    _s("mixed_ask_timeout_s", "float", float(c.MIXED_ASK_TIMEOUT_S),
       "If the GPU fails while recording and nobody answers, use the CPU after this long.", "s", 10.0, 3600.0),
    # -- disk and durability (app)
    _s("fsync_interval_s", "float", c.FSYNC_INTERVAL_S, "Most data at risk on a power cut.", "s", 0.5, 60.0),
    _s("csv_flush_interval_s", "float", c.CSV_FLUSH_INTERVAL_S, "Metadata CSV flush interval (0 = every frame).",
       "s", 0.0, 60.0),
    _s("disk_check_interval_s", "float", c.DISK_CHECK_INTERVAL_S, "How often free disk space is checked.", "s",
       0.5, 600.0),
    _s("disk_reserve_bytes", "int", c.DISK_RESERVE_BYTES, "Free space always left on the recording disk.", "bytes",
       0, 1024 ** 4),
    _s("os_drive_reserve_bytes", "int", c.OS_DRIVE_RESERVE_BYTES,
       "Extra free space kept when recording to the system drive.", "bytes", 0, 1024 ** 4),
    _s("writer_give_up_after_stop_s", "float", c.WRITER_GIVE_UP_AFTER_STOP_S,
       "After STOP, how long the writer keeps retrying a failing disk.", "s", 1.0, 3600.0),
    _s("hdd_rate_warn_bps", "float", c.HDD_RATE_WARN_BPS, "Warn when the RAW rate exceeds this (spinning disks).",
       "B/s", 1e6, 1e10),
    # -- camera transport (app)
    _s("pylon_buffer_bytes", "int", c.PYLON_BUFFER_BYTES, "Driver buffer memory per camera.", "bytes",
       16 * 1024 ** 2, 8 * 1024 ** 3),
    _s("retrieve_timeout_ms", "int", c.RETRIEVE_TIMEOUT_MS, "Wait per frame request before counting a timeout.",
       "ms", 10, 60_000),
    _s("no_frame_stall_s", "float", c.NO_FRAME_STALL_S, "No frame for this long = stall: reconnect the camera.", "s",
       0.5, 600.0),
    _s("reconnect_interval_s", "float", c.RECONNECT_INTERVAL_S, "Time between reconnect attempts.", "s", 0.1, 600.0),
    _s("camera_counter_poll_s", "float", c.CAMERA_COUNTER_POLL_S, "How often camera error counters are read.", "s",
       0.1, 600.0),
    _s("piopsin_hosts", "str", "", "PiOpsin cameras that are not found by themselves (behind a router): their "
       "addresses, separated by commas."),
    _s("piopsin_key", "str", "", "Access key of the PiOpsin cameras, if they have one."),
    # -- RAM (app)
    _s("pool_auto_max_bytes", "int", c.POOL_AUTO_MAX_BYTES, "Upper limit of the automatic RAM buffer.", "bytes",
       64 * 1024 ** 2, 64 * 1024 ** 3),
    _s("pool_auto_free_ram_fraction", "float", c.POOL_AUTO_FREE_RAM_FRACTION,
       "The automatic RAM buffer takes at most this share of free RAM.", "", 0.01, 0.9),
    _s("pool_min_frames", "int", c.POOL_MIN_FRAMES, "Smallest RAM buffer, in frames; below this recording refuses.",
       "frames", 4, 100_000),
    _s("ram_headroom_bytes", "int", c.RAM_HEADROOM_BYTES, "RAM always left free for the system.", "bytes", 0,
       64 * 1024 ** 3),
    _s("pylon_buffer_min_count", "int", c.PYLON_BUFFER_MIN, "Fewest driver buffers, whatever the frame size.",
       "buffers", 2, 10_000),
    _s("pylon_buffer_max_count", "int", c.PYLON_BUFFER_MAX, "Most driver buffers, whatever the frame size.",
       "buffers", 2, 10_000),
    # -- GUI (app)
    _s("display_update_ms", "int", c.DISPLAY_UPDATE_MS, "Live view refresh interval while idle.", "ms", 10, 5000),
    _s("display_update_ms_recording", "int", c.DISPLAY_UPDATE_MS_RECORDING,
       "Live view refresh interval while recording (slower leaves more CPU for recording).", "ms", 10, 5000),
    _s("status_update_ms", "int", c.STATUS_UPDATE_MS, "Status bar refresh interval.", "ms", 50, 10_000),
    _s("log_widget_max_lines", "int", c.LOG_WIDGET_MAX_LINES, "Lines kept in the on-screen log (the file keeps all).",
       "lines", 100, 1_000_000),
)

_BY_NAME = {s.name: s for s in SETTINGS}


def get(name: str) -> Setting:
    try:
        return _BY_NAME[name]
    except KeyError:
        raise ProfileError(f"{name}: unknown setting") from None


def parse_duration(text: str) -> timedelta | None:
    """'free' -> None (free run); 'HH:MM:SS' from 00:00:01 to 24:00:00 -> timedelta. Anything else is an error."""
    if not isinstance(text, str):
        raise ProfileError(f"duration: expected 'free' or 'HH:MM:SS', got {text!r}")
    if text.lower() == "free":
        return None
    m = _DURATION_RE.match(text)
    if not m:
        raise ProfileError(f"duration: {text!r} is not 'free' or 'HH:MM:SS'")
    h, mi, s = (int(x) for x in m.groups())
    if mi >= 60 or s >= 60:
        raise ProfileError(f"duration: {text!r} has minutes or seconds >= 60")
    value = timedelta(hours=h, minutes=mi, seconds=s)
    if value > MAX_DURATION:
        raise DurationTooLong(f"duration: {text} is longer than 24:00:00; use 'free' for longer runs")
    if value < MIN_DURATION:
        raise ProfileError(f"duration: {text} is shorter than 00:00:01; use 'free' for no limit")
    return value


def format_duration(value: timedelta | None) -> str:
    if value is None:
        return "free"
    total = int(value.total_seconds())
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def validate(name: str, value: Any) -> Any:
    """Check one value against its setting; returns the normalised value or raises ProfileError naming it."""
    s = get(name)

    def bad(why):
        return ProfileError(f"{name}: {why} (got {value!r})")

    if s.type == "duration":
        try:
            parse_duration(value)
        except ProfileError as exc:
            raise type(exc)(f"{name}: {exc}") from None
        return value
    if s.type == "roi":
        if value is None or value == []:
            return None
        if not (isinstance(value, (list, tuple)) and len(value) == 4 and all(isinstance(v, int) and v >= 0 for v in value)):
            raise bad("expected [x, y, width, height] of non-negative integers")
        return list(value)
    if s.type == "enum":
        if value not in (s.choices or ()):
            raise bad(f"must be one of {', '.join(s.choices or ())}")
        return value
    if s.type == "bool":
        if not isinstance(value, bool):
            raise bad("expected true or false")
        return value
    if s.type in ("str", "path"):
        if not isinstance(value, str):
            raise bad("expected text")
        return value
    if s.type == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise bad("expected a whole number")
    elif s.type == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise bad("expected a number")
        value = float(value)
    if s.min is not None and value < s.min:
        raise bad(f"below the minimum {s.min}")
    if s.max is not None and value > s.max:
        raise bad(f"above the maximum {s.max}")
    if s.name == "fps" and value <= 0:
        raise bad("must be above 0")
    return value
