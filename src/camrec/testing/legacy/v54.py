"""
Basler IR Recorder v5.4
=======================

Target camera:
    Basler ace 2 R Basic a2A2048-114umBAS (USB3 Vision)
Target software:
    pylon 26.08 / pypylon 26.x on Windows: portable bundle (build_portable.ps1)
    or conda env "basler"

Experiment profile:
    - Mono8, fixed exposure and gain, free-run 30.000 fps
    - camera Image ROI around the arena (cuts data volume, keeps optics)
    - 2x2 Average binning inside the camera by default (1x1 / 4x4 selectable)
    - physical IR-pass filter (there is no software IR-only mode)

Save path
---------
    camera (binning, ROI, timestamps, frame IDs, CRC: all done in the camera)
      -> pylon (OneByOne, buffers sized to ~256 MB)
      -> acquisition thread (highest thread priority)
           copies every frame into a pre-allocated RAM-pool slot
      -> RAW writer thread
           writes the frame IMMEDIATELY to
               <recording>/raw_staging/chunk_NNNNN.raw
           (unbuffered whole-frame writes), appends the camera metadata and a
           per-frame MD5 to chunk_NNNNN_metadata.csv, fsyncs every
           FSYNC_INTERVAL_S seconds
      -> chunk encoder thread (ffmpeg at below-normal priority)
           RAW chunk -> H.265 (default; H.264 / FFV1 selectable) MKV ->
           decoded again -> every frame checked: exact frame count, RAW
           MD5 = MD5 taken at acquisition, and for H.265/H.264 the decoded
           picture against the RAW (PSNR, bias); for FFV1 decoded MD5 =
           acquisition MD5 -> MKV fsynced -> only then RAW chunk deleted
      -> when the recording is complete and every chunk is verified:
           chunks joined into one file (stream copy, packet hashes checked)

The RAM pool is a shock absorber, not a staging area. It is normally empty
and only fills while the disk is stalled; without it the same frames would
be dropped inside the camera.

What survives what
    app crash / kill / frozen GUI   every frame already handed to the OS
    BSOD / power cut                everything up to the last fsync
    slow disk / busy CPU            RAM pool + pylon buffers absorb it; the
                                    encoder is suspended while the RAW writer
                                    needs the disk
    disk full / write error         writer retries, frames held in RAM
    USB disconnect / camera stall   auto-reconnect; recording continues in a
                                    new chunk; the outage is logged

When was each frame taken
-------------------------
Windows is not a real-time OS: under load the moment the PC SEES a frame moves
by 3-50 ms. So the time of a frame is never taken from the PC. The camera
latches its own hardware timestamp at exposure start and ships it with the
frame; the metadata CSV carries it as frame_time_ns / frame_time_utc, mapped to
real-world time by one anchor per segment (see CSV_HEADER). Intervals are
camera-accurate whatever the PC is doing; the PC's lateness is logged
separately as host_latency_us and used for nothing. The joined video is given
the frame rate the camera ACTUALLY ran at, measured from those timestamps, so
the video's own clock does not drift away from the recording (see the comment
block above TIMEBASE_HZ for the whole story, including what is deliberately
left for later: synchronising with other devices in the rig).

    python basler_ir_recorder.py --timing-report <folder>

reports, after the fact, the measured frame rate, the drift against nominal and
against the PC clock, the capture jitter and every dropped frame.

Unfinished RAW chunks (after a crash or early exit) are encoded + verified
with the RECOVER button, by the start-up scan, or headless:

    python basler_ir_recorder.py --recover <folder>

Loss is never silent: BlockID gaps, grab failures, CRC errors, pylon
missed-frame statistics, RAM-buffer waits and write retries are counted,
shown in the GUI, and logged to <recording>/events.csv and recording.log.
No program on a general-purpose Windows PC can guarantee zero frame loss;
this one is built so that loss is unlikely, and never undetected.
"""

from __future__ import annotations

import array
import argparse
import csv
import ctypes
import errno
import faulthandler
import hashlib
import io
import json
import logging
import logging.handlers
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import numpy as np
import cv2

try:
    from PIL import Image, ImageTk
except ImportError:
    Image = ImageTk = None

try:
    from pypylon import pylon
except ImportError:
    pylon = None


APP_NAME = "Basler IR Recorder v5.4"

CAMERA_MODEL = "a2A2048-114umBAS"
SENSOR_WIDTH, SENSOR_HEIGHT = 2064, 1552

DEFAULT_FPS = 30.0
DEFAULT_EXPOSURE_US = 10000.0
DEFAULT_GAIN_DB = 0.0
DEFAULT_MAX_DURATION = "05:00:00"
DEFAULT_CHUNK_MINUTES = 5.0
MIN_CHUNK_MINUTES = 5.0
MAX_CHUNK_MINUTES = 60.0

# Resolution is reduced INSIDE the camera (FPGA binning), never on the PC.
# This camera accepts 1, 2 or 4 (3 is silently turned into 2).
BINNING_CHOICES = (1, 2, 4)
DEFAULT_BINNING = 2
DEFAULT_BINNING_MODE = "Average"     # same brightness as 1x1, less noise
RES_LABELS = {1: "Full  2064 x 1552", 2: "Half  1032 x 776  (2x2)", 4: "Quarter  516 x 388  (4x4)"}

# Live view only (recorded data is never changed). Fixed factors, never
# adapted per frame, so the picture changes only when the scene does.
VIEW_CHOICES = {"Real values (x1)": 1, "Brighter x2": 2, "Brighter x4": 4,
                "Brighter x8": 8, "Brighter x16": 16}

# Acquisition / RAM buffering.
PYLON_BUFFER_BYTES = 256 * 1024 * 1024         # pylon driver buffers, sized by frame
PYLON_BUFFER_MIN, PYLON_BUFFER_MAX = 50, 600
CAMERA_COUNTER_POLL_S = 2.0
RETRIEVE_TIMEOUT_MS = 1000
NO_FRAME_STALL_S = 3.0
RECONNECT_INTERVAL_S = 2.0
POOL_AUTO_MAX_BYTES = 1024 * 1024 * 1024       # auto RAM pool: <= 1 GiB ...
POOL_AUTO_FREE_RAM_FRACTION = 0.25             # ... and <= 25 % of free RAM
POOL_MIN_FRAMES = 32
RAM_HEADROOM_BYTES = 512 * 1024 * 1024

# Disk.
FSYNC_INTERVAL_S = 5.0                         # max data at risk on power cut
CSV_FLUSH_INTERVAL_S = 0.0                     # metadata row hits the OS with its frame
DISK_CHECK_INTERVAL_S = 5.0
DISK_RESERVE_BYTES = 2 * 1024 ** 3
OS_DRIVE_RESERVE_BYTES = 15 * 1024 ** 3
WRITER_GIVE_UP_AFTER_STOP_S = 60.0
HDD_RATE_WARN_BPS = 60e6

# Encoder.
ENCODER_SUSPEND_POOL_FRACTION = 0.20
ENCODER_RESUME_POOL_FRACTION = 0.05
ENCODE_MAX_ATTEMPTS = 2
ENCODE_RETRY_DELAY_S = 10.0

# GUI.
STATUS_UPDATE_MS = 250
DISPLAY_UPDATE_MS = 50
DISPLAY_UPDATE_MS_RECORDING = 100
LOG_WIDGET_MAX_LINES = 2000

# Video codecs.
#   H265 (default) / H264: visually lossless. Every frame is kept, in order,
#       frame-accurate; the encoder stores differences between neighbouring
#       frames, so a static arena costs almost nothing. NOT bit-exact: sensor
#       noise is smoothed. Every frame is still decoded again and compared
#       with the RAW (PSNR, bias) before the RAW is deleted.
#   FFV1: bit-exact lossless, every frame an MD5 match. Stays huge because
#       sensor noise cannot be compressed (8 h at Half ~ 80-350 GB).
# Chunks are always MKV; when a recording is complete and every chunk is
# verified, the chunks are joined (stream copy, no re-encode) into one file.
DEFAULT_CODEC = "H265"
H265_CRF = 20                    # retune with --bench on real footage
H264_CRF = 20
GOP_FRAMES = 60                  # keyframe every 2 s at 30 fps: fast, exact seeking
LOSSY_PRESETS = ("medium", "fast", "faster", "veryfast")   # smallest/slowest first
DEFAULT_PRESET = "faster"        # until CHECK this PC has measured this PC
PRESET_SPEED_MARGIN = 1.5        # encode + check must run >= 1.5x the camera fps
MIN_FRAME_PSNR_DB = 30.0         # vs the noisy RAW; noise removal alone gives ~36-42 dB
MAX_MEAN_BIAS = 1.0              # grey levels; catches a range / format mistake
CODECS = {
    "H265": {"name": "H.265", "label": "H.265 - visually lossless, small (default)",
             "lossless": False, "crf": H265_CRF, "lib": "libx265",
             "est_ratio": 0.006, "joined_ext": ".mp4"},
    "H264": {"name": "H.264", "label": "H.264 - visually lossless, most compatible",
             "lossless": False, "crf": H264_CRF, "lib": "libx264",
             "est_ratio": 0.010, "joined_ext": ".mp4"},
    "FFV1": {"name": "FFV1", "label": "FFV1 - bit-exact lossless, very large",
             "lossless": True, "crf": None, "lib": "ffv1",
             "est_ratio": 0.6, "joined_ext": ".mkv"},
}
CODEC_BY_LABEL = {v["label"]: k for k, v in CODECS.items()}

# GPU (hardware) encoders: the graphics chip encodes, the CPU stays free for
# the camera and the disk. A GPU encoder is used ONLY after a test encode on
# this PC, in this program run, decoded back to the right pixels (same check
# as every real chunk). Each has a full-featured and a "safe" variant (no
# B-frames / AQ) for older GPUs. Quality values below give about the same
# file size as x265 CRF 20 (measured on noisy synthetic frames).
GPU_ENCODERS = {
    "H265": (("NVIDIA", "hevc_nvenc"), ("Intel", "hevc_qsv"), ("AMD", "hevc_amf")),
    "H264": (("NVIDIA", "h264_nvenc"), ("Intel", "h264_qsv"), ("AMD", "h264_amf")),
}
GPU_QUALITY = {"hevc_nvenc": 28, "h264_nvenc": 28, "hevc_qsv": 24, "h264_qsv": 24,
               "hevc_amf": 22, "h264_amf": 22}
GPU_VARIANTS = ("hq", "safe")
GPU_PROBE_TIMEOUT_S = 60
MIXED_ASK_TIMEOUT_S = 180        # GPU failed while recording: unanswered -> CPU (protects the disk)
ENCODER_CHOICES = {
    "auto": "Auto - GPU if the CPU is too slow",
    "cpu": "CPU only",
    "gpu": "GPU (graphics chip) if it works",
}
ENCODER_CHOICE_BY_LABEL = {v: k for k, v in ENCODER_CHOICES.items()}
DEFAULT_ENCODER_CHOICE = "auto"


def is_gpu_encoder(enc: str | None) -> bool:
    return bool(enc) and enc.split("_")[-1] in ("nvenc", "qsv", "amf")
VIDEO_CONTAINER = "mkv"
JOIN_MARK = "join"               # session.json flag: only v5.3+ sessions are ever joined
STAGING_DIRNAME = "raw_staging"
DECODED_MD5_SUFFIX = "_decoded_md5.txt"   # per chunk: MD5 of every decoded video frame
MIXED_WARNING_FILE = "MIXED-ENCODERS - READ ME.txt"
REAL_TIMESTAMPS_FILE = "REAL FRAME TIMES - READ ME.txt"
ACTIVE_MARKER = ".recording_active"

CSV_HEADER = [
    "chunk_frame_index", "received_index", "block_id", "frame_id",
    "camera_timestamp_ticks", "camera_timestamp_s",
    "frame_time_ns", "frame_time_utc",
    "system_time_ns", "system_time_utc", "host_latency_us", "monotonic_ns",
    "exposure_us", "gain_db", "crc_ok",
    "width", "height", "offset_x", "offset_y", "pixel_format",
    "segment", "raw_byte_offset", "md5",
]
# frame_time_ns / frame_time_utc: THE time of the frame, for analysis.
#   camera hardware timestamp (latched in the camera at exposure start, immune
#   to Windows scheduling) mapped onto real-world UTC by one anchor per
#   segment: the first frame of the segment pins the camera tick counter to the
#   host wall clock at that frame.
#       frame_time_ns = anchor_system_ns + (ticks - anchor_ticks) / freq * 1e9
#   So the ABSOLUTE position of a segment carries the host clock's one-off
#   error at its first frame (a few ms), while every INTERVAL inside the
#   segment is camera-accurate (sub-microsecond, load-independent). Re-anchored
#   on every segment because a camera reconnect restarts the tick counter.
#   Exposure midpoint, if that is what the analysis wants:
#       frame_time_ns + exposure_us * 1000 / 2
# host_latency_us: monotonic_ns minus the camera time, offset removed per
#   segment; i.e. how late the host saw this frame. Diagnostic only - this is
#   the number that moves by 3-50 ms under load, and nothing downstream uses it.

# ---------------------------------------------------------------------------
# Logging (file first: a crash must never take the log with it)
# ---------------------------------------------------------------------------

log = logging.getLogger("basler_recorder")
_GUI_LOG_QUEUE: queue.Queue = queue.Queue(maxsize=20000)
_FAULT_FILE = None

LOG_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-8s [%(threadName)s] %(message)s"
LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"


class _GuiQueueHandler(logging.Handler):
    def emit(self, record):
        try:
            _GUI_LOG_QUEUE.put_nowait(self.format(record))
        except queue.Full:
            pass
        except Exception:
            self.handleError(record)


def setup_logging(log_dir: Path, gui: bool) -> Path:
    global _FAULT_FILE
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = log_dir / f"session_{stamp}.log"

    log.setLevel(logging.INFO)
    log.propagate = False
    fmt = logging.Formatter(LOG_FORMAT, LOG_DATEFMT)

    fh = logging.handlers.RotatingFileHandler(
        path, maxBytes=50 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    log.addHandler(fh)

    if sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        log.addHandler(sh)

    if gui:
        gh = _GuiQueueHandler()
        gh.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%H:%M:%S"))
        log.addHandler(gh)

    # Hard crashes (segfault in a C extension) still leave a traceback.
    try:
        _FAULT_FILE = open(log_dir / "crash_faulthandler.log", "a", encoding="utf-8")
        _FAULT_FILE.write(f"\n=== session {stamp} pid={os.getpid()} ===\n")
        _FAULT_FILE.flush()
        faulthandler.enable(file=_FAULT_FILE, all_threads=True)
    except Exception:
        pass

    def _excepthook(exc_type, exc, tb):
        log.critical("UNHANDLED EXCEPTION", exc_info=(exc_type, exc, tb))

    def _thread_excepthook(args):
        name = args.thread.name if args.thread else "?"
        log.critical(
            f"UNHANDLED EXCEPTION in thread {name}",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook
    return path


class RateLimiter:
    """Log a repeating condition at most once per interval (with a count)."""

    def __init__(self):
        self._last = {}
        self._suppressed = {}
        self._lock = threading.Lock()

    def log(self, key, level, msg, interval=5.0) -> bool:
        now = time.monotonic()
        with self._lock:
            last = self._last.get(key)
            if last is not None and now - last < interval:
                self._suppressed[key] = self._suppressed.get(key, 0) + 1
                return False
            n = self._suppressed.pop(key, 0)
            self._last[key] = now
        if n:
            msg = f"{msg}  (+{n} similar suppressed)"
        log.log(level, msg)
        return True


RL = RateLimiter()

# ---------------------------------------------------------------------------
# Windows helpers (all no-ops elsewhere)
# ---------------------------------------------------------------------------

IS_WINDOWS = os.name == "nt"

HIGH_PRIORITY_CLASS = 0x00000080
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
CREATE_NO_WINDOW = 0x08000000
THREAD_PRIORITY_ABOVE_NORMAL = 1
THREAD_PRIORITY_HIGHEST = 2
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
WIN_DISK_FULL_ERRORS = {39, 112}   # ERROR_HANDLE_DISK_FULL, ERROR_DISK_FULL

if IS_WINDOWS:
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")
    _HANDLE = wintypes.HANDLE

    _k32.GetCurrentProcess.argtypes = []
    _k32.GetCurrentProcess.restype = _HANDLE
    _k32.SetPriorityClass.argtypes = [_HANDLE, wintypes.DWORD]
    _k32.SetPriorityClass.restype = wintypes.BOOL
    _k32.GetCurrentThread.argtypes = []
    _k32.GetCurrentThread.restype = _HANDLE
    _k32.SetThreadPriority.argtypes = [_HANDLE, ctypes.c_int]
    _k32.SetThreadPriority.restype = wintypes.BOOL
    _k32.SetThreadExecutionState.argtypes = [wintypes.DWORD]
    _k32.SetThreadExecutionState.restype = wintypes.DWORD
    _k32.SetFileInformationByHandle.argtypes = [_HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.SetFileInformationByHandle.restype = wintypes.BOOL
    _k32.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    _k32.GetVolumePathNameW.restype = wintypes.BOOL
    _k32.GetVolumeInformationW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD,
    ]
    _k32.GetVolumeInformationW.restype = wintypes.BOOL
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.CreateJobObjectW.restype = _HANDLE
    _k32.SetInformationJobObject.argtypes = [_HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.SetInformationJobObject.restype = wintypes.BOOL
    _k32.AssignProcessToJobObject.argtypes = [_HANDLE, _HANDLE]
    _k32.AssignProcessToJobObject.restype = wintypes.BOOL
    _ntdll.NtSuspendProcess.argtypes = [_HANDLE]
    _ntdll.NtSuspendProcess.restype = ctypes.c_long
    _ntdll.NtResumeProcess.argtypes = [_HANDLE]
    _ntdll.NtResumeProcess.restype = ctypes.c_long
    _k32.GetProcessWorkingSetSize.argtypes = [_HANDLE, ctypes.POINTER(ctypes.c_size_t),
                                              ctypes.POINTER(ctypes.c_size_t)]
    _k32.GetProcessWorkingSetSize.restype = wintypes.BOOL
    _k32.SetProcessWorkingSetSize.argtypes = [_HANDLE, ctypes.c_size_t, ctypes.c_size_t]
    _k32.SetProcessWorkingSetSize.restype = wintypes.BOOL
    _k32.VirtualLock.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    _k32.VirtualLock.restype = wintypes.BOOL
    _k32.GetLogicalDrives.argtypes = []
    _k32.GetLogicalDrives.restype = wintypes.DWORD
    _k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    _k32.GetDriveTypeW.restype = ctypes.c_uint

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    _k32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
    _k32.GlobalMemoryStatusEx.restype = wintypes.BOOL

    class _FILE_ALLOCATION_INFO(ctypes.Structure):
        _fields_ = [("AllocationSize", ctypes.c_int64)]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            (n, ctypes.c_uint64) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


def win_set_priority_class(cls) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return bool(_k32.SetPriorityClass(_k32.GetCurrentProcess(), cls))
    except Exception:
        return False


def win_set_thread_priority(level) -> bool:
    """Applies to the calling thread."""
    if not IS_WINDOWS:
        return False
    try:
        return bool(_k32.SetThreadPriority(_k32.GetCurrentThread(), level))
    except Exception:
        return False


ES_DISPLAY_REQUIRED = 0x00000002
_POWER_REQUEST = None          # handle from PowerCreateRequest (kept for the whole run)
_POWER_REASON = None           # keeps the reason string alive
_POWER_STATE = (False, False)


def win_keep_awake(on: bool, display: bool = False, reason: str = "Basler IR Recorder: recording / converting video"):
    """Stop Windows from going to sleep or hibernating by itself (idle
    timeout) while recording or converting - also with the screen locked.
    Uses a power request (shown by 'powercfg /requests' with the reason) and
    the thread execution state. On Modern Standby PCs (screen off = standby)
    display=True also keeps the screen from switching off.

    What NO program can block: closing a laptop lid set to 'sleep', the power
    button, Start > Sleep, critical battery, a forced update restart. Those
    are checked and warned about before START (power_warnings).

    Always called from the long-lived GUI thread (execution state is per thread)."""
    global _POWER_REQUEST, _POWER_REASON, _POWER_STATE
    if not IS_WINDOWS:
        return
    try:
        flags = ES_CONTINUOUS
        if on:
            flags |= ES_SYSTEM_REQUIRED | (ES_DISPLAY_REQUIRED if display else 0)
        _k32.SetThreadExecutionState(flags)
    except Exception:
        pass
    try:
        if _POWER_REQUEST is None:
            class _REASON(ctypes.Structure):
                _fields_ = [("Version", ctypes.c_ulong), ("Flags", ctypes.c_ulong),
                            ("SimpleReasonString", ctypes.c_wchar_p), ("_pad", ctypes.c_ubyte * 16)]
            _POWER_REASON = _REASON(0, 1, reason)        # POWER_REQUEST_CONTEXT_SIMPLE_STRING
            _k32.PowerCreateRequest.argtypes = [ctypes.c_void_p]
            _k32.PowerCreateRequest.restype = wintypes.HANDLE
            _k32.PowerSetRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
            _k32.PowerSetRequest.restype = wintypes.BOOL
            _k32.PowerClearRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
            _k32.PowerClearRequest.restype = wintypes.BOOL
            h = _k32.PowerCreateRequest(ctypes.byref(_POWER_REASON))
            if not h or h == wintypes.HANDLE(-1).value:
                return
            _POWER_REQUEST = h
        want = (on, on and display)
        old_sys, old_disp = _POWER_STATE
        # 1 = SystemRequired, 3 = ExecutionRequired (not suspended under Modern Standby), 0 = DisplayRequired
        for kind, now, before in ((1, want[0], old_sys), (3, want[0], old_sys), (0, want[1], old_disp)):
            if now and not before:
                _k32.PowerSetRequest(_POWER_REQUEST, kind)
            elif before and not now:
                _k32.PowerClearRequest(_POWER_REQUEST, kind)
        _POWER_STATE = want
    except Exception:
        pass


def power_info() -> dict:
    """What the power setup of this PC means for a long recording."""
    out = {"on_battery": None, "battery_percent": None, "lid_present": None, "lid_action_ac": None,
           "lid_action_dc": None, "modern_standby": None}
    if not IS_WINDOWS:
        return out
    try:
        class _SPS(ctypes.Structure):
            _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                        ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                        ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]
        s = _SPS()
        if _k32.GetSystemPowerStatus(ctypes.byref(s)):
            has_battery = s.BatteryFlag != 128 and s.BatteryFlag != 255
            out["on_battery"] = bool(has_battery and s.ACLineStatus == 0)
            out["battery_percent"] = s.BatteryLifePercent if s.BatteryLifePercent <= 100 else None
    except Exception:
        pass
    try:
        pp = ctypes.WinDLL("powrprof")
        caps = (ctypes.c_ubyte * 128)()
        if pp.GetPwrCapabilities(ctypes.byref(caps)):
            out["lid_present"] = bool(caps[2])          # SYSTEM_POWER_CAPABILITIES.LidPresent
            out["modern_standby"] = bool(caps[20])      # .AoAc (S0 low power idle)
        if out["lid_present"]:
            class _GUID(ctypes.Structure):
                _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort),
                            ("d", ctypes.c_ubyte * 8)]

            def guid(s):
                import uuid
                u = uuid.UUID(s)
                g = _GUID(u.time_low, u.time_mid, u.time_hi_version)
                g.d[:] = list(u.bytes[8:])
                return g
            scheme = ctypes.POINTER(_GUID)()
            if pp.PowerGetActiveScheme(None, ctypes.byref(scheme)) == 0:
                sub = guid("4f971e89-eebd-4455-a8de-9e59040e7347")     # SUB_BUTTONS
                lid = guid("5ca83367-6e45-459f-a27b-476b1d01c936")     # LIDACTION
                for key, fn in (("lid_action_ac", pp.PowerReadACValueIndex), ("lid_action_dc", pp.PowerReadDCValueIndex)):
                    v = wintypes.DWORD()
                    if fn(None, scheme, ctypes.byref(sub), ctypes.byref(lid), ctypes.byref(v)) == 0:
                        out[key] = int(v.value)                        # 0 nothing 1 sleep 2 hibernate 3 shut down
                ctypes.windll.kernel32.LocalFree(scheme)
    except Exception:
        pass
    return out


_LID_ACTIONS = {0: "do nothing", 1: "sleep", 2: "hibernate", 3: "shut down"}


def power_warnings(info: dict | None = None) -> list[str]:
    """Things that would stop a long recording and that no program can block."""
    i = info or power_info()
    w = []
    if i.get("on_battery"):
        w.append(f"The PC is running on BATTERY ({i.get('battery_percent') or '?'} %). Plug in the charger: on "
                 "low battery Windows hibernates or shuts down and the recording stops.")
    for key, where in (("lid_action_ac", "on the charger"), ("lid_action_dc", "on battery")):
        a = i.get(key)
        if a in (1, 2, 3) and (key == "lid_action_ac" or i.get("on_battery")):
            w.append(f"Closing the laptop LID makes this PC {_LID_ACTIONS[a].upper()} ({where}), which STOPS the "
                     "recording - no program can prevent that. Keep the lid open, or set 'When I close the lid: "
                     "Do nothing' (Control Panel > Power Options > Choose what closing the lid does).")
            break
    return w


def windows_shutdown_blocker(root, is_recording, on_power_event=None):
    """While recording, a Windows shutdown / restart / log-off is held with
    the reason 'recording in progress' (Windows shows it and offers Cancel),
    instead of the program being closed silently. Sleep and resume are
    reported to on_power_event('sleep' | 'resume'). Returns an object whose
    .set_reason(text | None) updates the reason, or None if unavailable."""
    if not IS_WINDOWS:
        return None
    try:
        u32 = ctypes.WinDLL("user32")
        cc = ctypes.WinDLL("comctl32")
        LRESULT = ctypes.c_ssize_t
        SUBCLASSPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                          wintypes.LPARAM, ctypes.c_size_t, ctypes.c_size_t)
        cc.SetWindowSubclass.argtypes = [wintypes.HWND, SUBCLASSPROC, ctypes.c_size_t, ctypes.c_size_t]
        cc.SetWindowSubclass.restype = wintypes.BOOL
        cc.DefSubclassProc.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        cc.DefSubclassProc.restype = LRESULT
        u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u32.GetAncestor.restype = wintypes.HWND
        u32.ShutdownBlockReasonCreate.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
        u32.ShutdownBlockReasonDestroy.argtypes = [wintypes.HWND]
        root.update_idletasks()
        hwnd = u32.GetAncestor(root.winfo_id(), 2) or root.winfo_id()      # GA_ROOT: the real top-level window

        class Blocker:
            def __init__(self):
                self.hwnd = hwnd
                self.reason = None

                def proc(h, msg, wp, lp, _uid, _ref):
                    try:
                        if msg == 0x0011 and is_recording():                  # WM_QUERYENDSESSION
                            log.critical("Windows wants to shut down / restart / log off DURING A RECORDING: "
                                         "held (Windows shows 'Recording in progress').")
                            return 0
                        if msg == 0x0218 and on_power_event is not None:      # WM_POWERBROADCAST
                            if wp == 0x0004:                                   # PBT_APMSUSPEND
                                on_power_event("sleep")
                            elif wp in (0x0007, 0x0012):                       # resume
                                on_power_event("resume")
                    except Exception:
                        pass
                    return cc.DefSubclassProc(h, msg, wp, lp)
                self._proc = SUBCLASSPROC(proc)                                # keep a reference
                if not cc.SetWindowSubclass(hwnd, self._proc, 0xB45E, 0):
                    raise OSError("SetWindowSubclass failed")

            def set_reason(self, text):
                if text == self.reason:
                    return
                if text:
                    u32.ShutdownBlockReasonCreate(self.hwnd, text)
                else:
                    u32.ShutdownBlockReasonDestroy(self.hwnd)
                self.reason = text
        return Blocker()
    except Exception as exc:
        log.warning(f"Shutdown protection not available: {exc}")
        return None


def win_set_dpi_awareness():
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def win_preallocate(fileobj, nbytes) -> bool:
    """Reserve disk clusters for a file without moving its end-of-file.

    Keeps the RAW chunk contiguous on an HDD (no fragmentation from the MKV
    growing at the same time) and fails early if the disk is too full."""
    if not IS_WINDOWS or nbytes <= 0:
        return False
    try:
        import msvcrt
        h = msvcrt.get_osfhandle(fileobj.fileno())
        info = _FILE_ALLOCATION_INFO(int(nbytes))
        return bool(_k32.SetFileInformationByHandle(h, 5, ctypes.byref(info), ctypes.sizeof(info)))
    except Exception:
        return False


def win_suspend(proc) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return _ntdll.NtSuspendProcess(int(proc._handle)) >= 0
    except Exception:
        return False


def win_resume(proc) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return _ntdll.NtResumeProcess(int(proc._handle)) >= 0
    except Exception:
        return False


_JOB = None
_JOB_LOCK = threading.Lock()


def win_bind_child_lifetime(proc) -> bool:
    """Put a child process in a kill-on-close job: if this program dies,
    Windows kills ffmpeg too, so no orphaned (possibly suspended) ffmpeg
    keeps a half-written MKV locked."""
    global _JOB
    if not IS_WINDOWS:
        return False
    try:
        with _JOB_LOCK:
            if _JOB is None:
                job = _k32.CreateJobObjectW(None, None)
                if not job:
                    return False
                info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
                info.BasicLimitInformation.LimitFlags = 0x2000   # KILL_ON_JOB_CLOSE
                if not _k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                    return False
                _JOB = job
        return bool(_k32.AssignProcessToJobObject(_JOB, int(proc._handle)))
    except Exception:
        return False


def available_ram_bytes() -> int | None:
    if not IS_WINDOWS:
        return None
    try:
        st = _MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(st)
        if _k32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return int(st.ullAvailPhys)
    except Exception:
        pass
    return None


def volume_filesystem(path) -> str | None:
    if not IS_WINDOWS:
        return None
    try:
        p = Path(path)
        while not p.exists() and p.parent != p:
            p = p.parent
        vol = ctypes.create_unicode_buffer(300)
        if not _k32.GetVolumePathNameW(str(p), vol, 300):
            return None
        fs = ctypes.create_unicode_buffer(300)
        if not _k32.GetVolumeInformationW(vol.value, None, 0, None, None, None, fs, 300):
            return None
        return fs.value
    except Exception:
        return None


_WS_BASE = None


def win_lock_memory(arrays) -> int:
    """Pin the recording buffer in physical RAM (VirtualLock), so that on a
    low-RAM PC Windows cannot page it out to disk mid-recording. Best effort;
    returns the number of bytes locked."""
    global _WS_BASE
    if not IS_WINDOWS or not arrays:
        return 0
    try:
        h = _k32.GetCurrentProcess()
        if _WS_BASE is None:
            mn, mx = ctypes.c_size_t(), ctypes.c_size_t()
            if not _k32.GetProcessWorkingSetSize(h, ctypes.byref(mn), ctypes.byref(mx)):
                return 0
            _WS_BASE = (mn.value, mx.value)
        total = sum(a.nbytes for a in arrays)
        new_min = _WS_BASE[0] + total + 64 * 1024 * 1024
        new_max = max(_WS_BASE[1], new_min) + 512 * 1024 * 1024
        if not _k32.SetProcessWorkingSetSize(h, new_min, new_max):
            return 0
        locked = 0
        for a in arrays:
            if not _k32.VirtualLock(ctypes.c_void_p(a.ctypes.data), a.nbytes):
                break
            locked += a.nbytes
        return locked
    except Exception:
        return 0


def fixed_drives() -> list[tuple[str, int]]:
    """[(root, free_bytes)] of local hard disks, largest free space first."""
    out = []
    if not IS_WINDOWS:
        return out
    try:
        mask = _k32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                root = f"{chr(65 + i)}:\\"
                if _k32.GetDriveTypeW(root) == 3:          # DRIVE_FIXED
                    try:
                        out.append((root, shutil.disk_usage(root).free))
                    except OSError:
                        pass
    except Exception:
        pass
    return sorted(out, key=lambda t: -t[1])


def windows_restart_pending() -> bool:
    """True if Windows Update is waiting to restart the PC (it may do so by
    itself in the middle of a long recording)."""
    if not IS_WINDOWS:
        return False
    try:
        import winreg
        for key in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired",
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending"):
            try:
                winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key))
                return True
            except OSError:
                pass
    except Exception:
        pass
    return False


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def utc_iso_ns(ns: int) -> str:
    return datetime.fromtimestamp(ns / 1e9, tz=timezone.utc).isoformat(timespec="microseconds")


def host_ns() -> int:
    """Host monotonic clock, in ns, at the FINEST resolution Windows offers.

    time.perf_counter_ns() is QueryPerformanceCounter on every Python version.
    time.monotonic_ns() was GetTickCount64 (15.6 ms steps!) up to Python 3.12
    and only became QPC in 3.13, so the conda env on an older interpreter used
    to log host arrival times quantised to 15.6 ms, which is useless for
    measuring capture jitter. Everything in this program that compares host
    times uses this one function, so they stay in one clock domain.

    This clock still measures when the HOST saw the frame, not when the camera
    took it: it is a load/latency diagnostic, never the time base. The time
    base is the camera's own hardware timestamp (camera_timestamp_ticks)."""
    return time.perf_counter_ns()


def mib(n: int) -> float:
    return n / (1024.0 * 1024.0)


def gb(n: float) -> float:
    return n / 1e9


def fmt_hms(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def safe_json(v):
    if isinstance(v, np.integer):
        return int(v)
    if isinstance(v, np.floating):
        return float(v)
    if isinstance(v, np.ndarray):
        return v.tolist()
    if isinstance(v, Path):
        return str(v)
    return str(v)


def parse_duration(s: str) -> float:
    parts = s.strip().split(":")
    if len(parts) != 3:
        raise ValueError("Duration must be HH:MM:SS.")
    h, m, sec = [float(x) for x in parts]
    if h < 0 or not (0 <= m < 60) or not (0 <= sec < 60):
        raise ValueError("Invalid duration.")
    return h * 3600 + m * 60 + sec


def sanitize_name(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:80] or "experiment"


def unique_dir(parent: Path, base: str) -> Path:
    p = parent / base
    n = 2
    while p.exists():
        p = parent / f"{base}_{n}"
        n += 1
    p.mkdir(parents=True)
    return p


def atomic_write_json(path: Path, data: dict):
    """Write-to-temp + fsync + rename: a crash leaves the old or the new
    file, never a half-written one."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=safe_json)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None


def fsync_file(path: Path):
    # FlushFileBuffers needs a handle with write access on Windows.
    with open(path, "r+b") as f:
        os.fsync(f.fileno())


def tail_text(path: Path, n=600) -> str:
    try:
        data = Path(path).read_bytes()[-n:]
        return data.decode("utf-8", errors="replace").strip()
    except Exception:
        return ""


def is_disk_full_error(exc: BaseException) -> bool:
    return getattr(exc, "errno", None) == errno.ENOSPC or getattr(exc, "winerror", None) in WIN_DISK_FULL_ERRORS


def is_system_drive(path: Path) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        drive = Path(path).resolve().drive.upper()
        return drive == os.environ.get("SystemDrive", "C:").upper()
    except Exception:
        return False


def clamp_inc(v, mn, mx, inc) -> int:
    inc = max(1, int(inc))
    v = max(int(mn), min(int(mx), int(v)))
    return int(mn) + ((v - int(mn)) // inc) * inc


def csv_line(fields) -> bytes:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerow(fields)
    return buf.getvalue().encode("utf-8")


def read_exact(f, mv: memoryview) -> int:
    got = 0
    n = len(mv)
    while got < n:
        k = f.readinto(mv[got:])
        if not k:
            break
        got += k
    return got


def _find_exe(name: str) -> str | None:
    p = shutil.which(name)
    if p:
        return p
    # Conda puts ffmpeg in <env>\Library\bin, which is only on PATH after
    # "conda activate". Look there too so double-click launches work.
    exe = name + (".exe" if IS_WINDOWS else "")
    here = Path(__file__).resolve().parent
    for d in (Path(sys.prefix) / "Library" / "bin", Path(sys.prefix) / "Scripts",
              Path(sys.prefix) / "bin", here):
        c = d / exe
        if c.is_file():
            return str(c)
    return None


def _bundled_ffmpeg() -> str | None:
    # Portable build: ffmpeg ships inside the imageio-ffmpeg wheel. Preferred
    # over PATH so an old ffmpeg installed on a lab PC is never picked up.
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        return p if p and Path(p).is_file() else None
    except Exception:
        return None


def detect_ffmpeg_tools():
    ffmpeg = _bundled_ffmpeg() or _find_exe("ffmpeg")
    ffprobe = _find_exe("ffprobe")

    def version(exe):
        if not exe:
            return None
        try:
            cp = subprocess.run(
                [exe, "-version"], capture_output=True, text=True, timeout=10,
                creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0,
            )
            first = (cp.stdout or cp.stderr).splitlines()
            return first[0].strip() if first else "version unknown"
        except Exception as exc:
            return f"version check failed: {exc}"

    v = version(ffmpeg)
    vt = None
    m = re.search(r"version\s+n?(\d+)\.(\d+)", v or "")
    if m:
        vt = (int(m.group(1)), int(m.group(2)))
    return {
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "ffmpeg_version": v,
        "version_tuple": vt,
        "available": bool(ffmpeg),
    }


# ---------------------------------------------------------------------------
# GenICam helpers
# ---------------------------------------------------------------------------

def node(camera, name):
    if camera is None:
        return None
    try:
        return getattr(camera, name)
    except Exception:
        return None


def node_writable(camera, name) -> bool:
    n = node(camera, name)
    try:
        return n is not None and (not hasattr(n, "IsWritable") or n.IsWritable())
    except Exception:
        return False


def get_value(camera, name, default=None):
    n = node(camera, name)
    if n is None:
        return default
    try:
        return n.Value
    except Exception:
        return default


def set_value(camera, name, value) -> tuple[bool, str]:
    n = node(camera, name)
    if n is None:
        return False, f"{name}: unavailable"
    try:
        if hasattr(n, "IsWritable") and not n.IsWritable():
            return False, f"{name}: not writable"
        n.Value = value
        return True, f"{name}={value}"
    except Exception as exc:
        return False, f"{name}: {exc}"


def enum_values(camera, name):
    n = node(camera, name)
    if n is None:
        return []
    try:
        return [str(x) for x in n.Symbolics]
    except Exception:
        return []


def node_limits(camera, name):
    n = node(camera, name)
    if n is None:
        return None
    try:
        mn, mx = int(n.Min), int(n.Max)
    except Exception:
        return None
    try:
        inc = int(n.Inc) or 1
    except Exception:
        inc = 1
    return mn, mx, inc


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


def est_ratio(codec: str, stats: "EncStats | None" = None) -> float:
    """Finished-video size / RAW size: measured if a chunk of this codec was
    verified in this run, else the codec's estimate."""
    r = stats.ratio(codec) if stats is not None else None
    return r or CODECS.get(codec, CODECS[DEFAULT_CODEC])["est_ratio"]


# ---------------------------------------------------------------------------
# RAM pool + append-only file
# ---------------------------------------------------------------------------

class FramePool:
    """Fixed set of frame buffers, allocated and touched when recording
    starts. Running out of RAM is detected up front, never mid-recording,
    and steady-state recording allocates nothing."""

    def __init__(self, n_frames: int, height: int, width: int):
        self.shape = (height, width)
        self.frame_bytes = height * width
        self.buffers = []
        for _ in range(n_frames):
            b = np.empty(self.shape, dtype=np.uint8)
            b.fill(0)   # commit physical pages now
            self.buffers.append(b)
        self.n = n_frames
        self._free = queue.Queue()
        for i in range(n_frames):
            self._free.put(i)
        self.high_water = 0

    def acquire(self, timeout: float | None):
        try:
            i = self._free.get(timeout=timeout) if timeout else self._free.get_nowait()
        except queue.Empty:
            return None
        used = self.n - self._free.qsize()
        if used > self.high_water:
            self.high_water = used
        return i

    def release(self, i: int):
        self._free.put(i)

    def free_memory(self):
        """Give the RAM back once the recording has finished writing."""
        self.buffers = []

    def used(self) -> int:
        return self.n - self._free.qsize()

    def fill_fraction(self) -> float:
        return self.used() / self.n if self.n else 0.0


class AppendFile:
    """Append-only binary file with an explicitly tracked committed size.

    No Python-side buffering: once write_all() returns, the bytes belong to
    the OS and survive a crash of this process. A failed write is rolled
    back to the last committed size, so the file never keeps a partial
    frame/row from a failed attempt."""

    def __init__(self, path: Path, preallocate: int = 0):
        self.path = Path(path)
        self.f = open(self.path, "xb", buffering=0)
        self.size = 0
        self.preallocated = win_preallocate(self.f, preallocate) if preallocate else False

    def write_all(self, data) -> int:
        mv = memoryview(data)
        if mv.ndim != 1 or mv.format != "B":
            mv = mv.cast("B")
        total = len(mv)
        done = 0
        while done < total:
            n = self.f.write(mv[done:])
            if not n:
                raise OSError(errno.EIO, f"short write to {self.path.name}")
            done += n
        self.size += total
        return total

    def rollback(self):
        try:
            self.f.seek(self.size)
            self.f.truncate(self.size)
        except Exception:
            pass

    def fsync(self):
        os.fsync(self.f.fileno())

    def close(self, sync=True):
        if self.f is None:
            return
        try:
            if sync:
                os.fsync(self.f.fileno())
        finally:
            self.f.close()
            self.f = None


# ---------------------------------------------------------------------------
# Recording session + RAW writer
# ---------------------------------------------------------------------------

class RecordingSession:
    def __init__(self, root: Path, width: int, height: int, fps: float,
                 chunk_minutes: float, max_duration_s: float, pool: FramePool,
                 camera_info: dict, settings: dict,
                 codec: str = DEFAULT_CODEC, preset: str = "", crf: float | None = None,
                 encoder: str = ""):
        self.root = Path(root)
        self.codec = codec
        self.preset = preset
        self.crf = crf
        self.encoder = encoder or CODECS[codec]["lib"]
        self.staging = self.root / STAGING_DIRNAME
        self.width = width
        self.height = height
        self.shape = (height, width)
        self.frame_bytes = width * height
        self.fps = fps
        self.chunk_minutes = chunk_minutes
        self.frames_per_chunk = max(1, int(round(chunk_minutes * 60 * fps)))
        self.max_ns = int(max_duration_s * 1e9)
        self.pool = pool
        self.camera_info = camera_info
        self.settings = settings

        # Camera tick frequency and the camera-tick -> real-world-time anchors.
        # One anchor per segment: a camera reconnect restarts the camera's tick
        # counter, so a segment is the longest stretch over which the camera
        # clock is continuous. Written by the writer thread only, and copied
        # into every chunk info JSON + recording_summary.json so the timing
        # report can redo the mapping without the program.
        try:
            self.timestamp_frequency = float(camera_info.get("timestamp_tick_frequency_hz") or 0) or None
        except (TypeError, ValueError):
            self.timestamp_frequency = None
        self.anchors: dict[int, dict] = {}

        self.q = queue.SimpleQueue()          # frames, events, segment breaks, _END
        self.accepting = True
        self.finished = threading.Event()
        self.start_mono_ns = host_ns()
        self.start_system_ns = time.time_ns()
        self.stop_reason = None
        self.writer_state = "ok"
        self.writer = None
        self.log_handler = None
        self.stats = RecStats()
        self.stats_lock = threading.Lock()

    def snapshot(self) -> RecStats:
        with self.stats_lock:
            return RecStats(**asdict(self.stats))


@dataclass
class _OpenChunk:
    index: int
    stem: str
    raw: AppendFile
    csv: AppendFile
    raw_path: Path
    csv_path: Path
    info_path: Path
    info: dict
    segment: int
    frames: int = 0
    rows: list = field(default_factory=list)
    rows_written: int = 0
    end_received_index: int | None = None
    end_block_id: int | None = None
    end_frame_id: int | None = None
    end_system_ns: int | None = None


class RawChunkWriter:
    """Writes every frame to disk the moment it arrives.

    Chunks are rotated by frame count. Each chunk gets an info JSON at
    *open* time (so a crash still leaves the geometry), a metadata CSV with
    a per-frame MD5, and is handed to the encoder when closed."""

    def __init__(self, session: RecordingSession, encoder, post_event, stop_cb):
        self.s = session
        self.encoder = encoder
        self.post = post_event
        self.stop_cb = stop_cb
        self.chunk: _OpenChunk | None = None
        self.next_index = 0
        self.segment = 0
        self.thread = None
        self.events_f = None
        self.give_up = False
        self._no_cam_clock_logged = False
        now = time.monotonic()
        self._last_csv_flush = now
        self._last_fsync = now
        self._last_disk_check = 0.0
        self._fps_t0 = time.perf_counter()
        self._fps_n = 0

    def start(self):
        # Not a daemon: interpreter exit waits for queued frames to be written.
        self.thread = threading.Thread(target=self._run, name="RawWriter", daemon=False)
        self.thread.start()

    # ---------------- main loop ----------------------------------------------

    def _run(self):
        win_set_thread_priority(THREAD_PRIORITY_ABOVE_NORMAL)
        s = self.s
        crashed = False
        try:
            try:
                self._open_events_file()
            except OSError as exc:
                log.error(f"events.csv could not be opened ({exc}); events go to recording.log only.")
            while True:
                try:
                    item = s.q.get(timeout=0.5)
                except queue.Empty:
                    self._periodic()
                    continue
                if item is _END:
                    break
                if isinstance(item, FramePacket):
                    self._handle_frame(item)
                elif isinstance(item, EventItem):
                    self._write_event(item)
                elif isinstance(item, SegmentBreak):
                    self._write_event(EventItem("camera_lost", item.reason))
                    self._close_chunk(f"camera lost: {item.reason}")
                    self.segment += 1
                self._periodic()
        except Exception:
            crashed = True
            log.critical(
                "RAW WRITER CRASHED - recording stopped. Chunks already written are kept.\n"
                + traceback.format_exc()
            )
            self.post("recording_fault", reason="RAW writer crashed")
            try:
                self.stop_cb("RAW writer crashed")
            except Exception:
                pass
            self._drain_after_crash()
        finally:
            try:
                self._close_chunk("writer crash" if crashed else "recording end")
            except Exception:
                log.critical("Closing last RAW chunk failed:\n" + traceback.format_exc())
            self._finish(crashed)

    def _drain_after_crash(self):
        """Hand every queued pool slot back so the acquisition thread can
        never block on a dead writer."""
        lost = 0
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            try:
                item = self.s.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is _END:
                break
            if isinstance(item, FramePacket):
                self.s.pool.release(item.slot)
                lost += 1
        if lost:
            with self.s.stats_lock:
                self.s.stats.lost_unwritable += lost
            log.critical(f"{lost} queued frame(s) could not be written after the writer crash.")

    def _finish(self, crashed):
        s = self.s
        st = s.snapshot()
        summary = {
            "application": APP_NAME,
            "recording": s.root.name,
            "start_system_utc": utc_iso_ns(s.start_system_ns),
            "end_system_utc": utc_iso_ns(time.time_ns()),
            "stop_reason": s.stop_reason,
            "writer_crashed": crashed,
            "frames_recorded": st.recorded,
            "raw_bytes_written": st.bytes_written,
            "chunks": st.chunks_closed,
            "frames_missing_during_recording": st.gaps_in_recording,
            "frames_lost_unwritable": st.lost_unwritable,
            "write_retries": st.write_retries,
            "ram_pool_frames": s.pool.n,
            "ram_pool_high_water": s.pool.high_water,
            "fps": s.fps,
            "frames_per_chunk": s.frames_per_chunk,
            "fsync_interval_s": FSYNC_INTERVAL_S,
            "timestamp_tick_frequency_hz": s.timestamp_frequency,
            "clock_anchors": [s.anchors[k] for k in sorted(s.anchors)],
        }
        try:
            atomic_write_json(s.root / "recording_summary.json", summary)
        except Exception as exc:
            log.error(f"Could not write recording_summary.json: {exc}")
        if self.events_f is not None:
            try:
                self.events_f.flush()
                os.fsync(self.events_f.fileno())
                self.events_f.close()
            except Exception:
                pass
        try:
            (s.staging / ACTIVE_MARKER).unlink(missing_ok=True)
        except Exception:
            pass
        if self.encoder is not None:
            # Joins once the last chunk is verified (or now, if it already is).
            self.encoder.submit_join(s.root)
        log.info(
            f"RECORDING FINISHED: {st.recorded:,} frames written in {st.chunks_closed} chunk(s) | "
            f"missing during recording: {st.gaps_in_recording} | unwritable: {st.lost_unwritable} | "
            f"{s.root}"
        )
        if s.log_handler is not None:
            log.removeHandler(s.log_handler)
            try:
                s.log_handler.close()
            except Exception:
                pass
        s.pool.free_memory()
        s.finished.set()
        self.post("recording_finished", root=str(s.root))

    # ---------------- frames -------------------------------------------------

    def _handle_frame(self, p: FramePacket):
        s = self.s
        try:
            if self.chunk is None and not self._open_chunk(p):
                self._count_lost(p, "chunk could not be opened")
                return
            c = self.chunk
            mv = memoryview(p.array).cast("B")
            md5 = hashlib.md5(mv, usedforsecurity=False).hexdigest()
            offset = c.raw.size
            if not self._retry(lambda: c.raw.write_all(mv), "RAW frame write", c.raw.rollback):
                self._count_lost(p, "write failed")
                return
            frame_ns, latency_us = self._real_time(p, c.segment)
            c.rows.append([
                c.frames, p.received_index, p.block_id, p.frame_id,
                p.camera_timestamp_ticks, p.camera_timestamp_s,
                frame_ns if frame_ns is not None else "",
                utc_iso_ns(frame_ns) if frame_ns is not None else "",
                p.system_time_ns, utc_iso_ns(p.system_time_ns),
                "" if latency_us is None else round(latency_us, 1), p.monotonic_ns,
                p.exposure_us, p.gain_db, p.crc_ok,
                p.width, p.height, p.offset_x, p.offset_y, p.pixel_format,
                c.segment, offset, md5,
            ])
            c.frames += 1
            c.end_received_index = p.received_index
            c.end_block_id = p.block_id
            c.end_frame_id = p.frame_id
            c.end_system_ns = p.system_time_ns
            with s.stats_lock:
                s.stats.recorded += 1
                s.stats.bytes_written += len(mv)
            self._fps_n += 1
        finally:
            s.pool.release(p.slot)

        if self.chunk is not None and self.chunk.frames >= s.frames_per_chunk:
            self._close_chunk("chunk complete")

    def _real_time(self, p: FramePacket, segment: int):
        """Camera tick -> real-world UTC ns, plus the host's lateness in us.

        The first frame of a segment pins the camera's tick counter to the host
        wall clock at that frame; every later frame of the segment is placed by
        the CAMERA's own clock relative to that pin. Windows can stall for
        50 ms without moving these numbers by a microsecond.

        Returns (None, None) when the camera gives no timestamp (chunk mode
        unavailable): then only the host columns exist and the recording's
        timing is host-accurate at best. That case is logged once."""
        s = self.s
        ts = p.camera_timestamp_ticks
        freq = s.timestamp_frequency
        if ts is None or not freq:
            if not self._no_cam_clock_logged:
                self._no_cam_clock_logged = True
                log.error("NO CAMERA TIMESTAMP: frame_time_ns/_utc stay empty and frame times can "
                          "only be taken from the host clock (jitters by milliseconds under load). "
                          "Check that chunk mode / ChunkTimestamp is enabled on this camera.")
            return None, None
        a = s.anchors.get(segment)
        if a is None:
            a = {
                "segment": segment,
                "anchor_ticks": ts,
                "anchor_tick_frequency_hz": freq,
                "anchor_system_time_ns": p.system_time_ns,
                "anchor_system_utc": utc_iso_ns(p.system_time_ns),
                "anchor_host_ns": p.monotonic_ns,
                "anchor_frame_id": p.frame_id,
                "anchor_received_index": p.received_index,
            }
            s.anchors[segment] = a
            log.info(f"Camera clock anchored for segment {segment}: camera tick {ts} "
                     f"= {a['anchor_system_utc']} (tick frequency {freq:,.0f} Hz). Every frame time "
                     "in this segment is placed by the camera's own clock from this point.")
            self._write_event(EventItem("clock_anchor", f"segment={segment} ticks={ts} "
                                                        f"utc={a['anchor_system_utc']}"))
        # Integer arithmetic on purpose. A UTC time in nanoseconds is ~1.7e18,
        # and float64 can only resolve ~400 ns that far from zero, so adding
        # the camera's offset as a float would throw away a hundred nanoseconds
        # of the very precision this whole mechanism exists to keep. Only the
        # offset itself (small) goes through a float.
        cam_rel_ns = (ts - a["anchor_ticks"]) * (1e9 / freq)
        frame_ns = int(a["anchor_system_time_ns"]) + int(round(cam_rel_ns))
        latency_us = ((p.monotonic_ns - a["anchor_host_ns"]) - cam_rel_ns) / 1000.0
        return frame_ns, latency_us

    def _count_lost(self, p: FramePacket, why: str):
        with self.s.stats_lock:
            self.s.stats.lost_unwritable += 1
        RL.log("lost_unwritable", logging.CRITICAL,
               f"FRAME LOST (could not be written to disk: {why}) received_index={p.received_index}", 2.0)
        self._write_event(EventItem("frame_lost_unwritable", why))

    def _retry(self, op, what, rollback=None) -> bool:
        """Run a disk operation until it succeeds. Frames wait in the RAM
        pool meanwhile. Only after STOP plus WRITER_GIVE_UP_AFTER_STOP_S of
        continuous failure are the remaining frames given up."""
        s = self.s
        attempt = 0
        first = None
        while True:
            if self.give_up and attempt:
                return False
            try:
                op()
                if attempt:
                    log.warning(f"{what}: recovered after {attempt} retr{'y' if attempt == 1 else 'ies'}.")
                    s.writer_state = "ok"
                    self.post("writer_ok")
                return True
            except OSError as exc:
                if rollback is not None:
                    rollback()
                attempt += 1
                now = time.monotonic()
                first = first or now
                s.writer_state = "DISK FULL" if is_disk_full_error(exc) else "write error"
                with s.stats_lock:
                    s.stats.write_retries += 1
                RL.log(
                    "writer_retry", logging.CRITICAL,
                    f"{what} FAILED ({s.writer_state}: {exc}). Retrying; frames are held in "
                    f"the RAM buffer ({s.pool.used()}/{s.pool.n} used).", 5.0,
                )
                if not s.accepting and now - first > WRITER_GIVE_UP_AFTER_STOP_S:
                    self.give_up = True
                    log.critical("Recording stopped and the disk is still failing: "
                                 "giving up on the remaining queued frames.")
                    return False
                time.sleep(min(0.05 * (2 ** min(attempt, 6)), 2.0))

    # ---------------- chunks -------------------------------------------------

    def _open_chunk(self, p: FramePacket) -> bool:
        s = self.s
        idx = self.next_index
        stem = f"chunk_{idx:05d}"
        raw_path = s.staging / f"{stem}.raw"
        csv_path = s.staging / f"{stem}_metadata.csv"
        info_path = s.staging / f"{stem}_info.json"
        info = {
            "application": APP_NAME,
            "recording": s.root.name,
            "chunk": {
                "index": idx,
                "stem": stem,
                "status": "recording",
                "width": s.width,
                "height": s.height,
                "pixel_format": "Mono8",
                "ffmpeg_pix_fmt": "gray",
                "frame_bytes": s.frame_bytes,
                "fps": s.fps,
                "frames_per_chunk_target": s.frames_per_chunk,
                "segment": self.segment,
                "start_received_index": p.received_index,
                "start_block_id": p.block_id,
                "start_frame_id": p.frame_id,
                "start_system_time_ns": p.system_time_ns,
                "start_system_utc": utc_iso_ns(p.system_time_ns),
                "codec": s.codec,
                "encoder": s.encoder,
                "preset": s.preset,
                "crf": s.crf,
            },
            "camera": s.camera_info,
            "settings": s.settings,
        }
        holder = {}

        def op():
            raw = csvf = None
            try:
                s.staging.mkdir(parents=True, exist_ok=True)
                atomic_write_json(info_path, info)
                raw = AppendFile(raw_path, preallocate=s.frames_per_chunk * s.frame_bytes)
                csvf = AppendFile(csv_path)
                csvf.write_all(csv_line(CSV_HEADER))
            except Exception:
                for f in (raw, csvf):
                    if f is not None:
                        try:
                            f.close(sync=False)
                        except Exception:
                            pass
                for pth in (raw_path, csv_path):
                    try:
                        pth.unlink(missing_ok=True)
                    except Exception:
                        pass
                raise
            holder["raw"], holder["csv"] = raw, csvf

        if not self._retry(op, f"Opening {stem}"):
            return False
        raw = holder["raw"]
        if not raw.preallocated and IS_WINDOWS:
            RL.log("prealloc", logging.WARNING,
                   f"{stem}: could not reserve {mib(s.frames_per_chunk * s.frame_bytes):,.0f} MiB "
                   "for the chunk (disk nearly full?).", 60)
        self.chunk = _OpenChunk(
            index=idx, stem=stem, raw=raw, csv=holder["csv"],
            raw_path=raw_path, csv_path=csv_path, info_path=info_path,
            info=info, segment=self.segment,
        )
        self.next_index += 1
        return True

    def _flush_csv(self, c: _OpenChunk) -> bool:
        if not c.rows:
            return True
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerows(c.rows)
        data = buf.getvalue().encode("utf-8")
        try:
            c.csv.write_all(data)
        except OSError as exc:
            c.csv.rollback()
            RL.log("csv_fail", logging.ERROR,
                   f"{c.stem}: metadata CSV write failed ({exc}); rows kept in memory, will retry.", 10)
            return False
        c.rows_written += len(c.rows)
        c.rows.clear()
        return True

    def _close_chunk(self, reason: str):
        c = self.chunk
        if c is None:
            return
        self.chunk = None
        s = self.s

        for _ in range(10):
            if self._flush_csv(c):
                break
            time.sleep(0.5)
        for af in (c.raw, c.csv):
            try:
                af.close(sync=True)
            except OSError as exc:
                log.error(f"{c.stem}: fsync/close of {af.path.name} failed: {exc}")

        if c.frames == 0:
            for pth in (c.raw_path, c.csv_path, c.info_path):
                try:
                    pth.unlink(missing_ok=True)
                except Exception:
                    pass
            return

        ch = c.info["chunk"]
        ch.update({
            "status": "closed",
            "frame_count": c.frames,
            "raw_bytes": c.raw.size,
            "end_received_index": c.end_received_index,
            "end_block_id": c.end_block_id,
            "end_frame_id": c.end_frame_id,
            "end_system_utc": utc_iso_ns(c.end_system_ns) if c.end_system_ns else None,
            "close_reason": reason,
            "csv_rows_written": c.rows_written,
            "csv_complete": not c.rows,
            # How the frame_time_ns column of THIS chunk's CSV was produced.
            "clock_anchor": s.anchors.get(c.segment),
            "timestamp_tick_frequency_hz": s.timestamp_frequency,
        })
        try:
            atomic_write_json(c.info_path, c.info)
        except OSError as exc:
            # The open-time JSON + RAW size are still enough for the encoder.
            log.error(f"{c.stem}: could not update info JSON ({exc}).")

        with s.stats_lock:
            s.stats.chunks_closed += 1
        log.info(
            f"RAW chunk closed: {c.stem} | {c.frames:,} frames | "
            f"{mib(c.raw.size):,.1f} MiB | {reason}"
        )
        if self.encoder is not None:
            self.encoder.submit(ChunkJob(
                raw_path=c.raw_path, staging_dir=s.staging, final_dir=s.root,
                stem=c.stem, width=s.width, height=s.height, fps=s.fps,
                frame_count=c.frames, codec=s.codec, preset=s.preset, crf=s.crf,
                encoder=s.encoder,
            ))
        else:
            log.warning(f"{c.stem}: no encoder available; RAW kept for RECOVER.")

    # ---------------- events / housekeeping ----------------------------------

    def _open_events_file(self):
        path = self.s.root / "events.csv"
        new = not path.exists()
        self.events_f = open(path, "a", newline="", encoding="utf-8", buffering=1)
        self._events_csv = csv.writer(self.events_f)
        if new:
            self._events_csv.writerow(["system_time_utc", "system_time_ns", "event", "count", "detail"])

    def _write_event(self, ev: EventItem):
        if ev.kind == "frame_gap":
            with self.s.stats_lock:
                self.s.stats.gaps_in_recording += ev.count
        if self.events_f is None:
            return
        try:
            self._events_csv.writerow(
                [utc_iso_ns(ev.system_time_ns), ev.system_time_ns, ev.kind, ev.count, ev.detail]
            )
        except Exception as exc:
            RL.log("events_fail", logging.ERROR, f"events.csv write failed: {exc}", 30)

    def _periodic(self):
        s = self.s
        now = time.monotonic()
        c = self.chunk
        if c is not None and now - self._last_csv_flush >= CSV_FLUSH_INTERVAL_S:
            self._last_csv_flush = now
            self._flush_csv(c)

        if now - self._last_fsync >= FSYNC_INTERVAL_S:
            self._last_fsync = now
            t0 = time.perf_counter()
            if c is not None:
                try:
                    c.raw.fsync()
                    c.csv.fsync()
                except OSError as exc:
                    RL.log("fsync_fail", logging.ERROR, f"fsync failed: {exc}", 30)
            if self.events_f is not None:
                try:
                    self.events_f.flush()
                    os.fsync(self.events_f.fileno())
                except Exception:
                    pass
            dt = time.perf_counter() - t0
            if dt > 1.0:
                RL.log("fsync_slow", logging.INFO, f"fsync took {dt:.1f} s (slow disk; RAM buffer covers it).", 60)

        pc = time.perf_counter()
        if pc - self._fps_t0 >= 1.0:
            with s.stats_lock:
                s.stats.writer_fps = self._fps_n / (pc - self._fps_t0)
            self._fps_n = 0
            self._fps_t0 = pc

        if now - self._last_disk_check >= DISK_CHECK_INTERVAL_S:
            self._last_disk_check = now
            try:
                free = shutil.disk_usage(s.root).free
                with s.stats_lock:
                    s.stats.disk_free = free
                if free < DISK_RESERVE_BYTES + s.frames_per_chunk * s.frame_bytes:
                    RL.log("low_disk", logging.CRITICAL,
                           f"LOW DISK SPACE: {gb(free):.1f} GB free on the recording drive. "
                           "Free space now or recording will stall.", 30)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Chunk encoder / verifier
# ---------------------------------------------------------------------------

@dataclass
class ChunkJob:
    raw_path: Path
    staging_dir: Path
    final_dir: Path
    stem: str
    width: int
    height: int
    fps: float
    frame_count: int | None = None      # None: derive from RAW size (recovery)
    recovery: bool = False
    attempt: int = 1
    not_before: float = 0.0
    codec: str = "FFV1"                 # sessions without a codec field are v5.2 = FFV1
    preset: str = ""
    crf: float | None = None            # quality value of the encoder (CRF / CQ / QP)
    encoder: str = ""                   # ffmpeg encoder; "" = the codec's CPU encoder
    gpu_failures: int = 0

    @property
    def frame_bytes(self) -> int:
        return self.width * self.height


@dataclass
class JoinJob:
    """Join the verified chunks of one finished recording into one file."""
    root: Path
    not_before: float = 0.0


def video_settings(codec: str | None, preset: str | None, crf,
                   encoder: str | None = None) -> tuple[str, str, float | None, str]:
    """Normalise (codec, preset, quality, encoder) read from a JSON file."""
    codec = codec if codec in CODECS else "FFV1"
    if CODECS[codec]["lossless"]:
        return codec, "", None, CODECS[codec]["lib"]
    gpu_names = {e for _, e in GPU_ENCODERS.get(codec, ())}
    if encoder in gpu_names:
        preset = preset if preset in GPU_VARIANTS else GPU_VARIANTS[-1]
        default_q = GPU_QUALITY[encoder]
    else:
        encoder = CODECS[codec]["lib"]
        preset = preset if preset in LOSSY_PRESETS else DEFAULT_PRESET
        default_q = CODECS[codec]["crf"]
    try:
        crf = float(crf)
    except (TypeError, ValueError):
        crf = float(default_q)
    return codec, preset, crf, encoder


def find_pending_raw_chunks(folder: Path, exclude_dirs=()) -> list[Path]:
    """RAW chunks never verified. Accepts an output folder, a recording
    folder or a raw_staging folder; also finds v4.0 leftovers."""
    folder = Path(folder)
    found = set()
    for pat in ("chunk_*.raw", f"{STAGING_DIRNAME}/chunk_*.raw",
                f"*/{STAGING_DIRNAME}/chunk_*.raw", "*/chunk_*.raw"):
        for p in folder.glob(pat):
            if p.is_file():
                found.add(p.resolve())
    excl = {Path(d).resolve() for d in exclude_dirs}
    return sorted(p for p in found if p.parent not in excl)


def job_from_staged_raw(raw_path: Path) -> ChunkJob:
    raw_path = Path(raw_path)
    staging = raw_path.parent
    stem = raw_path.stem
    final = staging.parent if staging.name == STAGING_DIRNAME else staging

    w = h = fps = None
    codec = preset = crf = encoder = None
    info = read_json(staging / f"{stem}_info.json") or read_json(final / f"{stem}_info.json")
    if info:
        ch = info.get("chunk", {}) or {}
        w = ch.get("width") or info.get("Width")          # v5 / v4 layouts
        h = ch.get("height") or info.get("Height")
        fps = ch.get("fps") or info.get("AcquisitionFrameRate")
        codec, preset, crf, encoder = ch.get("codec"), ch.get("preset"), ch.get("crf"), ch.get("encoder")
    sess = read_json(final / "session.json") or {}
    if codec is None:
        rec = sess.get("recording") or {}
        codec, preset, crf, encoder = rec.get("codec"), rec.get("preset"), rec.get("crf"), rec.get("encoder")
    codec, preset, crf, encoder = video_settings(codec, preset, crf, encoder)

    if not (w and h):
        for cp in (staging / f"{stem}_metadata.csv", final / f"{stem}_metadata.csv"):
            if not cp.exists():
                continue
            try:
                with open(cp, newline="", encoding="utf-8", errors="replace") as f:
                    r = csv.DictReader(f)
                    row = next(r, None)
                if row and row.get("width") and row.get("height"):
                    w, h = int(row["width"]), int(row["height"])
                    break
            except Exception:
                pass

    if not (w and h):
        raise RuntimeError(f"{raw_path.name}: cannot determine frame size (no info JSON or CSV).")

    if not fps:
        fps = (sess.get("settings") or {}).get("fps") or DEFAULT_FPS

    return ChunkJob(
        raw_path=raw_path, staging_dir=staging, final_dir=final, stem=stem,
        width=int(w), height=int(h), fps=float(fps), frame_count=None, recovery=True,
        codec=codec, preset=preset, crf=crf, encoder=encoder,
    )


def load_csv_md5s(paths) -> dict[int, str]:
    for p in paths:
        p = Path(p)
        if not p.exists():
            continue
        out = {}
        try:
            with open(p, newline="", encoding="utf-8", errors="replace") as f:
                r = csv.reader(f)
                header = next(r, None)
                if not header or "md5" not in header or "chunk_frame_index" not in header:
                    return {}
                i_idx = header.index("chunk_frame_index")
                i_md5 = header.index("md5")
                for row in r:
                    try:
                        m = row[i_md5]
                        if len(m) == 32:
                            out[int(row[i_idx])] = m
                    except (IndexError, ValueError):
                        continue    # torn last line after a crash
        except Exception:
            return {}
        return out
    return {}


def ffv1_args(width: int, height: int) -> list[str]:
    """FFV1 level 3, every frame a keyframe, CRC per slice. Golomb-Rice coder:
    measured ~2x faster than the range coder on noisy IR frames at the same
    size, which is what lets one laptop CPU keep up with 30 fps encode plus
    full decode verification."""
    m = min(width, height)
    slices = 24 if m >= 600 else (16 if m >= 256 else 4)
    return ["-c:v", "ffv1", "-level", "3", "-coder", "rice", "-context", "0",
            "-g", "1", "-slices", str(slices), "-slicecrc", "1"]


def lossy_args(codec: str, preset: str, crf: float) -> list[str]:
    """H.265 / H.264, constant quality, 8-bit 4:2:0 (what EthoVision, Windows
    and every ffmpeg-based tool decode). Full range: grey 0..255 is stored as
    luma 0..255 unchanged (limited range would squeeze it into 16..235).
    Closed GOP of GOP_FRAMES with fixed keyframes: exact seeking, and chunks
    with identical settings can be joined by stream copy."""
    common = ["-vf", "scale=in_range=pc:out_range=pc,format=yuv420p", "-color_range", "pc",
              "-preset", preset, "-crf", f"{crf:g}"]
    if codec == "H265":
        return ["-c:v", "libx265", *common, "-x265-params",
                f"keyint={GOP_FRAMES}:min-keyint={GOP_FRAMES}:scenecut=0:open-gop=0:"
                "range=full:log-level=error"]
    if codec == "H264":
        return ["-c:v", "libx264", *common, "-profile:v", "high",
                "-g", str(GOP_FRAMES), "-keyint_min", str(GOP_FRAMES), "-sc_threshold", "0"]
    raise ValueError(f"not a lossy codec: {codec}")


def gpu_args(encoder: str, variant: str, q: float) -> list[str]:
    """GPU encoder, constant quality, same picture path as the CPU encoders:
    full-range 8-bit 4:2:0 (nv12, which every GPU encoder takes), fixed
    keyframe interval, every keyframe an IDR (exact seeking, clean joins)."""
    vf = ["-vf", "scale=in_range=pc:out_range=pc,format=nv12", "-color_range", "pc"]
    q = float(q)
    hq = variant == "hq"
    if encoder.endswith("_nvenc"):
        return vf + ["-c:v", encoder, "-preset", "p5" if hq else "p4", "-tune", "hq",
                     "-rc", "vbr", "-cq", f"{q:g}", "-b:v", "0", "-g", str(GOP_FRAMES),
                     "-forced-idr", "1", "-bf", "2" if hq else "0"] + (["-temporal-aq", "1"] if hq else [])
    if encoder.endswith("_qsv"):
        return vf + ["-c:v", encoder, "-preset", "slower" if hq else "medium",
                     "-global_quality", f"{q:g}",
                     *(["-look_ahead", "0"] if encoder == "h264_qsv" else []),
                     "-g", str(GOP_FRAMES), "-idr_interval", "0", "-bf", "2" if hq else "0"]
    if encoder.endswith("_amf"):
        qi = int(round(q))
        a = vf + ["-c:v", encoder, "-quality", "quality" if hq else "balanced",
                  "-rc", "cqp", "-qp_i", str(qi), "-qp_p", str(qi + 2), "-g", str(GOP_FRAMES)]
        if encoder == "h264_amf":
            a += ["-qp_b", str(qi + 4), "-bf", "2" if hq else "0"]
        return a
    raise ValueError(f"not a GPU encoder: {encoder}")


def encoder_args(codec: str, preset: str, crf, width: int, height: int, encoder: str = "") -> list[str]:
    if CODECS[codec]["lossless"]:
        return ffv1_args(width, height)
    if is_gpu_encoder(encoder):
        return gpu_args(encoder, preset, crf)
    return lossy_args(codec, preset, crf)


def encoder_label(codec: str, encoder: str, preset: str, crf) -> str:
    if CODECS[codec]["lossless"]:
        return "FFV1 (bit-exact)"
    where = (f"GPU {encoder}" if is_gpu_encoder(encoder) else f"CPU {CODECS[codec]['lib']}")
    q = "CQ" if (encoder or "").endswith("_nvenc") else (
        "QP" if (encoder or "").endswith("_amf") else ("ICQ" if (encoder or "").endswith("_qsv") else "CRF"))
    return f"{CODECS[codec]['name']} {where}, {q} {crf:g}, preset '{preset}'"


def probe_gpu_encoders(ffmpeg: str, codecs=("H265", "H264"), w: int = 640, h: int = 480,
                       n: int = 45) -> dict:
    """GPU availability check. For each codec, the first GPU encoder (and
    variant) that opens on this PC AND decodes back to n frames that pass
    the same per-frame check as a real chunk. Returns
    {codec: {"encoder", "vendor", "preset", "quality"} or None,
     "_notes": [why the others were not used]}."""
    import tempfile
    flags = (CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS) if IS_WINDOWS else 0
    out = {"_notes": []}
    fb = w * h
    with tempfile.TemporaryDirectory() as td:
        raw, vid = Path(td) / "p.raw", Path(td) / "p.mkv"
        _synthetic_raw(raw, w, h, n)
        for codec in codecs:
            out[codec] = None
            for vendor, enc in GPU_ENCODERS.get(codec, ()):
                for variant in GPU_VARIANTS:
                    q = GPU_QUALITY[enc]
                    try:
                        vid.unlink(missing_ok=True)
                        cp = subprocess.run(
                            [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                             "-f", "rawvideo", "-pix_fmt", "gray", "-video_size", f"{w}x{h}", "-framerate", "30",
                             "-i", str(raw), "-fps_mode", "passthrough", *gpu_args(enc, variant, q),
                             "-f", "matroska", str(vid)],
                            capture_output=True, text=True, errors="replace", timeout=GPU_PROBE_TIMEOUT_S,
                            creationflags=flags)
                        if cp.returncode or not vid.exists():
                            why = (cp.stderr.strip().splitlines() or ["no output"])[-1][:160]
                            out["_notes"].append(f"{vendor} {enc} ({variant}): does not open - {why}")
                            continue
                        dec = subprocess.run(
                            [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(vid),
                             "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                            capture_output=True, timeout=GPU_PROBE_TIMEOUT_S, creationflags=flags).stdout
                        if len(dec) != n * fb:
                            out["_notes"].append(f"{vendor} {enc} ({variant}): {len(dec) // fb} of {n} frames came back")
                            continue
                        bad = None
                        with open(raw, "rb") as rf:
                            for i in range(n):
                                psnr, bias, _ = frame_quality(memoryview(dec)[i * fb:(i + 1) * fb],
                                                              memoryview(rf.read(fb)))
                                if psnr < MIN_FRAME_PSNR_DB or abs(bias) > MAX_MEAN_BIAS:
                                    bad = f"frame {i}: PSNR {psnr:.1f} dB, bias {bias:+.2f}"
                                    break
                        if bad:
                            out["_notes"].append(f"{vendor} {enc} ({variant}): wrong picture - {bad}")
                            continue
                        out[codec] = {"encoder": enc, "vendor": vendor, "preset": variant, "quality": q}
                        break
                    except subprocess.TimeoutExpired:
                        out["_notes"].append(f"{vendor} {enc} ({variant}): no answer in {GPU_PROBE_TIMEOUT_S} s")
                    except Exception as exc:
                        out["_notes"].append(f"{vendor} {enc} ({variant}): {exc}")
                if out[codec]:
                    break
    return out


def choose_encoder(codec: str, choice: str, width: int, height: int, fps: float,
                   speed: dict | None, gpu: dict | None) -> tuple[str, str, float | None, str]:
    """(encoder, preset, quality, reason) for one recording.
    auto: CPU when this PC's CPU keeps up (smallest files), else the GPU
          (if it passed the availability check), else the CPU anyway (the
          RAW backlog is finished after the recording).
    cpu / gpu: as asked; gpu falls back to the CPU if no GPU works."""
    if CODECS[codec]["lossless"]:
        return CODECS[codec]["lib"], "", None, "lossless"
    g = (gpu or {}).get(codec)
    cpu_preset, cpu_why = choose_preset(codec, width, height, fps, speed)
    cpu = (CODECS[codec]["lib"], cpu_preset, float(CODECS[codec]["crf"]))
    gpu_pick = (g["encoder"], g["preset"], float(g["quality"])) if g else None
    if choice == "cpu":
        return (*cpu, f"CPU chosen; {cpu_why}")
    if choice == "gpu":
        if gpu_pick:
            return (*gpu_pick, f"GPU chosen: {g['vendor']} {g['encoder']} passed the check on this PC")
        return (*cpu, "GPU chosen but no GPU encoder works on this PC; using the CPU")
    cpu_fps = encoder_fps_estimate(codec, cpu_preset, width, height, speed)
    if cpu_fps is not None and cpu_fps >= PRESET_SPEED_MARGIN * fps:
        return (*cpu, f"auto: the CPU keeps up ({cpu_why})")
    if gpu_pick:
        why = ("CPU speed never measured" if cpu_fps is None else f"CPU only ~{cpu_fps:.0f} fps")
        return (*gpu_pick, f"auto: {why}, using the GPU ({g['vendor']} {g['encoder']}, checked on this PC)")
    return (*cpu, f"auto: no working GPU; {cpu_why}")


def choose_preset(codec: str, width: int, height: int, fps: float, speed: dict | None) -> tuple[str, str]:
    """Slowest (= smallest file) preset that this PC runs fast enough, from
    the table CHECK this PC measured. Returns (preset, reason)."""
    if CODECS[codec]["lossless"]:
        return "", "lossless"
    table = (speed or {}).get(codec) or {}
    ref_px = (speed or {}).get("pixels")
    if not table or not ref_px:
        return DEFAULT_PRESET, "default: this PC was never measured (run CHECK this PC)"
    need = PRESET_SPEED_MARGIN * fps
    scale = ref_px / max(1, width * height)
    for p in LOSSY_PRESETS:
        if p in table and table[p] * scale >= need:
            return p, f"{table[p] * scale:.0f} fps measured for {width}x{height}, needs {need:.0f}"
    p = LOSSY_PRESETS[-1]
    got = table.get(p, 0) * scale
    return p, (f"fastest preset only {got:.0f} fps for {width}x{height} (needs {need:.0f}): the "
               "encoder will fall behind and catch up after the recording")


def frame_quality(dec: memoryview, raw: memoryview) -> tuple[float, float, int]:
    """(PSNR dB, mean bias decoded-raw, max abs error) of one Mono8 frame.
    cv2 does the arithmetic in C without temporary arrays."""
    d = np.frombuffer(dec, np.uint8)
    r = np.frombuffer(raw, np.uint8)
    n = d.size
    sse = cv2.norm(d, r, cv2.NORM_L2SQR)
    maxabs = int(cv2.norm(d, r, cv2.NORM_INF))
    bias = (cv2.sumElems(d)[0] - cv2.sumElems(r)[0]) / n
    psnr = 99.0 if sse == 0 else min(99.0, 10.0 * np.log10(65025.0 * n / sse))
    return float(psnr), float(bias), maxabs


# ---------------------------------------------------------------------------
# Joining the chunks of a finished recording into one file
# ---------------------------------------------------------------------------

def joined_path(root: Path, codec: str, mixed: bool = False) -> Path:
    tag = "_MIXED-ENCODERS" if mixed else ""
    return Path(root) / f"{Path(root).name}{tag}{CODECS[codec]['joined_ext']}"


def chunk_stems(root: Path) -> list[str]:
    """Every chunk this recording ever had: info JSONs, RAWs, MKVs."""
    root = Path(root)
    stems = set()
    for d in (root, root / STAGING_DIRNAME):
        for p in d.glob("chunk_*_info.json"):
            stems.add(p.name[: -len("_info.json")])
        for p in d.glob("chunk_*.raw"):
            stems.add(p.stem)
    for p in root.glob("chunk_*.mkv"):
        stems.add(p.stem)
    return sorted(stems)


def join_precheck(root: Path) -> tuple[bool, str]:
    """Cheap test: should this recording be joined (or its join finished) now?"""
    root = Path(root)
    sess = read_json(root / "session.json") or {}
    if not (sess.get("recording") or {}).get(JOIN_MARK):
        return False, "recorded before v5.3 (never joined automatically)"
    staging = root / STAGING_DIRNAME
    if (staging / ACTIVE_MARKER).exists():
        return False, "recording active"
    # No summary but no active marker either: the program ended without
    # writing one (power cut / killed); the recovery removed the marker.
    summary = read_json(root / "recording_summary.json") or {}
    joined = summary.get("joined") or {}
    if joined.get("file"):
        left = [s for s in joined.get("chunks", []) if (root / f"{s}.mkv").exists()]
        return (True, "clean-up") if left else (False, "already joined")
    if any(staging.glob("chunk_*.raw")):
        return False, "chunks still waiting to be encoded and verified"
    if not any(root.glob("chunk_*.mkv")):
        return False, "no chunk videos"
    return True, ""


def find_unjoined_sessions(folder: Path) -> list[Path]:
    """Finished v5.3+ recordings in FOLDER (or FOLDER itself) not joined yet."""
    folder = Path(folder)
    out = []
    for d in [folder, *(p for p in folder.iterdir() if p.is_dir())] if folder.is_dir() else []:
        if (d / "session.json").exists() and join_precheck(d)[0]:
            out.append(d)
    return out


def parse_framemd5(path: Path) -> tuple[list[str], str, list[int], int]:
    """(packet hashes, extradata hash, pts, timebase denominator) of stream 0
    from an ffmpeg framemd5 file written with -c copy (= hashes of the stored
    packets).

    The timebase matters: pts are in container ticks, and what that tick is
    worth differs per format (Matroska quantises to 1 ms whatever is asked of
    it, MP4 takes the timescale it is given). Frame times are only ever
    checked against a tick computed in the timebase that comes back here."""
    hashes, pts, extradata, tb = [], [], "", 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if line.startswith("#"):
                # "#extradata 0,    2437, 632c7ea3..." (size, md5 of the codec header)
                if re.match(r"#extradata 0[,:]", line):
                    extradata = line.split(",")[-1].strip()
                # "#tb 0: 1/1000"
                m = re.match(r"#tb 0:\s*(\d+)/(\d+)", line)
                if m and int(m.group(1)) == 1:
                    tb = int(m.group(2))
                continue
            parts = [x.strip() for x in line.split(",")]
            if len(parts) < 6 or parts[0] != "0":
                continue
            pts.append(int(parts[2]))
            hashes.append(parts[5])
    return hashes, extradata, pts, tb


# ---------------------------------------------------------------------------
# Frame timing: what the CAMERA says about when each frame was taken
#
# Windows is not a real-time OS: under load the moment the host SEES a frame
# moves by 3-50 ms, and so does anything timed by the host clock. None of that
# touches the numbers used here. The camera latches its own hardware timestamp
# at exposure start and ships it with the frame (ChunkTimestamp, 1 tick = 1 ns
# on this USB3 Vision camera), so:
#   - INTERVALS between frames are camera-accurate, whatever the PC is doing
#   - absolute wall-clock position comes from one anchor per segment (see
#     CSV_HEADER), so it carries the host clock's one-off error at the anchor
#     frame only, and does not accumulate
#   - dropped frames are counted from the camera's FrameID, not guessed from
#     timing
#
# FUTURE (not implemented, deliberately): synchronising the camera clock with
# other devices in the rig - DAQ, stimulus, TTL, a second camera. The camera
# crystal and the DAQ crystal drift apart by tens of ppm, so the mapping above
# is only good inside this one camera's world. The intended route, when the
# rig needs it, is HARDWARE and needs no software clock tricks:
#   1. Camera Line out set to ExposureActive (one pulse per exposure). Wire it
#      to a spare DAQ input and record it with the behaviour/ephys data. Every
#      pulse is one row of the metadata CSV, in order, so the two data sets
#      align exactly with no clock fitting at all.
#   2. Or run the camera as trigger slave (TriggerMode On, TriggerSource
#      Line1) from the rig's master clock: then the camera cannot drift from
#      the rig by construction, and the frame rate is whatever the master says.
#   3. Only if neither is wired: fit camera_timestamp_s against the other
#      device's clock (linear, 2 parameters) over the whole session and store
#      the fit. Software-only, and the weakest of the three.
# Whichever is chosen, the per-frame camera timestamps recorded now are what
# makes it possible later; nothing has to be re-recorded.
# ---------------------------------------------------------------------------

TIMEBASE_HZ = 1_000_000          # video container ticks per second (1 us)
CFR_TOLERANCE_FRACTION = 0.25    # |dt - period| above this x period = not CFR
DRIFT_WARN_PPM = 200.0           # camera vs host clock; above this, say so


def _num(v, cast=float):
    try:
        if v is None or v == "":
            return None
        return cast(v)
    except (TypeError, ValueError):
        return None


def metadata_csv_paths(root: Path) -> list[Path]:
    """The metadata CSV(s) of a recording: the merged one written by the join
    if it exists, else every chunk CSV in order (also inside raw_staging, so a
    recording that was never joined can still be analysed)."""
    root = Path(root)
    merged = root / f"{root.name}_metadata.csv"
    if merged.exists():
        return [merged]
    out = sorted(root.glob("chunk_*_metadata.csv"))
    out += sorted((root / STAGING_DIRNAME).glob("chunk_*_metadata.csv"))
    return out


def read_frame_table(paths) -> dict:
    """Per-frame timing of a whole recording, in capture order, as compact
    columns (array.array, 8 bytes per value). A column-per-field table instead
    of a row of objects per frame because an 8 h recording is ~900,000 frames:
    as dicts that is hundreds of MB, and this runs while ffmpeg is joining.

    Missing values: frame_id/ticks = -1, times = 0 (no frame is at epoch 0).
    Torn last lines (crash, power cut) are skipped, never guessed."""
    cols = {k: array.array("q") for k in ("frame_id", "ticks", "frame_ns", "system_ns", "segment",
                                         "chunk_index")}
    cols["latency_us"] = array.array("d")
    chunks: list[str] = []
    for p in paths:
        p = Path(p)
        if not p.exists():
            continue
        stem_from_file = p.name.replace("_metadata.csv", "")
        with open(p, newline="", encoding="utf-8", errors="replace") as f:
            r = csv.reader(f)
            header = next(r, None) or []
            if "chunk_frame_index" not in header:
                continue
            ix = {name: header.index(name) for name in
                  ("frame_id", "camera_timestamp_ticks", "frame_time_ns", "system_time_ns",
                   "host_latency_us", "segment", "chunk") if name in header}

            def get(row, name, cast=int, default=-1):
                i = ix.get(name)
                if i is None:
                    return default
                v = _num(row[i], cast)
                return default if v is None else v

            for row in r:
                if len(row) != len(header):
                    continue
                stem = row[ix["chunk"]] if "chunk" in ix else stem_from_file
                if not chunks or chunks[-1] != stem:
                    chunks.append(stem)
                cols["chunk_index"].append(len(chunks) - 1)
                cols["frame_id"].append(get(row, "frame_id"))
                cols["ticks"].append(get(row, "camera_timestamp_ticks"))
                cols["frame_ns"].append(get(row, "frame_time_ns", default=0))
                cols["system_ns"].append(get(row, "system_time_ns", default=0))
                cols["segment"].append(get(row, "segment", default=0))
                cols["latency_us"].append(get(row, "host_latency_us", float, float("nan")))
    out = {k: np.frombuffer(v, dtype=np.int64 if v.typecode == "q" else np.float64)
           for k, v in cols.items()}
    out["chunks"] = chunks
    out["n"] = len(out["frame_id"])
    return out


def analyse_frame_timing(tab: dict, nominal_fps: float) -> dict:
    """Capture drift, jitter and frame drops of one recording, from the
    camera's own clock. Pure analysis: reads nothing, writes nothing."""
    n = tab["n"]
    out: dict = {
        "frames_in_metadata": n,
        "nominal_fps": nominal_fps,
        "time_source": "none",
        "segments": [],
        "gaps": [],
        "frames_missing": 0,
        "measured_fps": None,
        "drift_vs_nominal_ppm": None,
        "host_clock_drift_ppm": None,
        "cfr_ok": None,
        "problems": [],
    }
    if not n:
        out["problems"].append("no per-frame metadata found")
        return out

    cam_ns = tab["frame_ns"]
    have_cam = int(np.count_nonzero(cam_ns > 0))
    if have_cam == n:
        out["time_source"] = "camera hardware timestamp"
    elif have_cam:
        out["time_source"] = f"camera hardware timestamp ({have_cam}/{n} frames)"
        out["problems"].append(f"{n - have_cam} frame(s) carry no camera timestamp")
    else:
        out["time_source"] = "HOST CLOCK ONLY (no camera timestamp in the metadata)"
        out["problems"].append(
            "no camera timestamps: frame times are host timestamps and jitter with system load")

    # The time of each frame: camera clock where there is one, host clock only
    # as a last resort, so a recording made without chunk mode still reports.
    t_all = np.where(cam_ns > 0, cam_ns, tab["system_ns"]).astype(np.float64)

    fid = tab["frame_id"]

    # One segment = one stretch over which the camera's tick counter ran
    # without a reset (a USB reconnect restarts it, and the frame times are
    # re-anchored to the host clock there). FrameID restarts with it, so BOTH
    # the frame-drop count and the measured rate are computed per segment: a
    # reconnect is a break in the recording, not 7,000 dropped frames.
    span_ns_total = 0.0
    steps_total = 0
    all_dt: list[np.ndarray] = []
    for seg in np.unique(tab["segment"]):
        where = np.nonzero(tab["segment"] == seg)[0]
        m = tab["segment"] == seg
        t = t_all[m]
        t = t[t > 0]
        info = {"segment": int(seg), "frames": int(len(where))}

        # Frames the camera acquired but the PC never got: FrameID counts them,
        # whatever the cause (dropped in the camera, lost on the USB link).
        kn = where[fid[where] >= 0]
        if len(kn) >= 2:
            f = fid[kn]
            step = np.diff(f)
            bad = np.nonzero(step > 1)[0]
            missing = int(step[step > 1].sum() - len(bad))
            info["frames_missing"] = missing
            out["frames_missing"] += missing
            for k in bad:
                if len(out["gaps"]) >= 1000:
                    break
                j = int(kn[k + 1])
                out["gaps"].append({
                    "segment": int(seg),
                    "after_frame_id": int(f[k]), "next_frame_id": int(f[k + 1]),
                    "missing": int(step[k] - 1),
                    "chunk": tab["chunks"][int(tab["chunk_index"][j])] if tab["chunks"] else "",
                    "utc": utc_iso_ns(int(t_all[j])) if t_all[j] > 0 else None,
                })

        if len(t) >= 2:
            dt = np.diff(t)
            all_dt.append(dt)
            sf = fid[m]
            sf = sf[sf >= 0]
            # Steps of the CAMERA, not of the file: a dropped frame still
            # advanced the camera by one period, so counting FrameID steps is
            # what makes measured_fps immune to drops.
            steps = int(sf[-1] - sf[0]) if len(sf) >= 2 else (len(t) - 1)
            span = float(t[-1] - t[0])
            if steps > 0 and span > 0:
                span_ns_total += span
                steps_total += steps
                info["measured_fps"] = steps / (span / 1e9)
            info.update({
                "duration_s": span / 1e9,
                "first_utc": utc_iso_ns(int(t[0])),
                "last_utc": utc_iso_ns(int(t[-1])),
                "dt_ms_min": float(dt.min()) / 1e6,
                "dt_ms_max": float(dt.max()) / 1e6,
                "dt_ms_median": float(np.median(dt)) / 1e6,
                "dt_ms_sd": float(dt.std()) / 1e6,
            })
        out["segments"].append(info)

    if steps_total > 0 and span_ns_total > 0:
        measured = steps_total / (span_ns_total / 1e9)
        out["measured_fps"] = measured
        if nominal_fps > 0:
            out["drift_vs_nominal_ppm"] = (measured / nominal_fps - 1.0) * 1e6
            out["seconds_lost_per_hour_vs_nominal"] = (1.0 - nominal_fps / measured) * 3600.0

    # Camera clock against the host wall clock: how far the two crystals drift
    # apart. Only diagnostic; nothing downstream uses the host clock.
    both = (cam_ns > 0) & (tab["system_ns"] > 0)
    if int(np.count_nonzero(both)) >= 100:
        cam = cam_ns[both].astype(np.float64)
        sysn = tab["system_ns"][both].astype(np.float64)
        if cam[-1] - cam[0] > 1e9:
            slope = np.polyfit((cam - cam[0]) / 1e9, (sysn - cam) / 1e9, 1)[0]
            out["host_clock_drift_ppm"] = float(slope) * 1e6
            out["host_latency_us"] = {
                "median": float(np.nanmedian(tab["latency_us"])),
                "p99": float(np.nanpercentile(tab["latency_us"], 99)),
                "max": float(np.nanmax(tab["latency_us"])),
            } if np.isfinite(tab["latency_us"]).any() else None

    if all_dt:
        dt = np.concatenate(all_dt)
        period = 1e9 / (out["measured_fps"] or nominal_fps or 30.0)
        dev = np.abs(dt - period)
        # Steps across a gap are long on purpose; judge CFR on the rest.
        inliers = dev[dt < period * 1.5]
        out["jitter"] = {
            "period_ms": period / 1e6,
            "max_abs_deviation_ms": float(dev.max()) / 1e6,
            "max_abs_deviation_ms_excluding_gaps": (float(inliers.max()) / 1e6
                                                    if inliers.size else 0.0),
            "p99_abs_deviation_ms": float(np.percentile(dev, 99)) / 1e6,
            "sd_ms": float(dt.std()) / 1e6,
        }
        tol = period * CFR_TOLERANCE_FRACTION
        out["cfr_ok"] = bool(out["frames_missing"] == 0
                             and (not inliers.size or inliers.max() <= tol)
                             and len(out["segments"]) <= 1)
        if not out["cfr_ok"]:
            out["problems"].append(
                "frame times are NOT a constant grid: "
                + ", ".join(filter(None, [
                    f"{out['frames_missing']} frame(s) missing" if out["frames_missing"] else "",
                    f"{len(out['segments'])} segments (camera reconnected)" if len(out["segments"]) > 1 else "",
                    (f"jitter up to {float(inliers.max()) / 1e6:.1f} ms"
                     if inliers.size and inliers.max() > tol else ""),
                ])))
    if out.get("host_clock_drift_ppm") is not None and abs(out["host_clock_drift_ppm"]) > DRIFT_WARN_PPM:
        out["problems"].append(
            f"camera and PC clocks drift apart by {out['host_clock_drift_ppm']:.0f} ppm "
            f"({abs(out['host_clock_drift_ppm']) * 3.6:.1f} ms per hour); frame times follow the CAMERA")
    return out


def write_timestamps_v2(path: Path, tab: dict) -> int:
    """Matroska v2 timestamp file: one real frame time per line, in ms from
    the first frame, in the video's frame order.

    This is the exact timing ffmpeg's CLI cannot put into a stream copy (it can
    only compute timestamps from an expression, not read a per-frame list). The
    file is written next to the video so the timing is never lost, and can be
    applied losslessly later:
        mkvmerge -o timed.mkv --timestamps 0:<this file> <video>"""
    if not tab["n"]:
        return 0
    t = np.where(tab["frame_ns"] > 0, tab["frame_ns"], tab["system_ns"]).astype(np.float64)
    if not (t > 0).all():
        return 0
    ms = (t - t[0]) / 1e6
    # mkvmerge needs strictly increasing times; equal times can only come from
    # a clock that did not move, never from two real exposures.
    ms = np.maximum.accumulate(ms + np.arange(len(ms)) * 1e-6)
    tmp = Path(path).with_name(Path(path).name + ".partial")
    with open(tmp, "w", encoding="ascii", newline="\n") as f:
        f.write("# timestamp format v2\n")
        for v in ms:
            f.write(f"{v:.6f}\n")
    os.replace(tmp, path)
    return int(len(ms))


def timing_report_text(root: Path, res: dict) -> str:
    L = [f"{APP_NAME} - frame timing report",
         f"recording : {Path(root).name}",
         f"written   : {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
         f"time base : {res['time_source']}",
         ""]
    L.append(f"frames in metadata        : {res['frames_in_metadata']:,}")
    L.append(f"frames missing (FrameID)  : {res['frames_missing']:,}")
    if res.get("measured_fps"):
        L.append(f"nominal frame rate        : {res['nominal_fps']:.6f} fps")
        L.append(f"MEASURED frame rate       : {res['measured_fps']:.6f} fps "
                 f"(from the camera clock, dropped frames accounted for)")
        L.append(f"drift vs nominal          : {res['drift_vs_nominal_ppm']:+.0f} ppm "
                 f"({res.get('seconds_lost_per_hour_vs_nominal', 0.0):+.2f} s per hour of video)")
    if res.get("host_clock_drift_ppm") is not None:
        L.append(f"camera vs PC clock        : {res['host_clock_drift_ppm']:+.0f} ppm "
                 f"({res['host_clock_drift_ppm'] * 3.6:+.1f} ms per hour)")
    j = res.get("jitter")
    if j:
        L.append("")
        L.append(f"frame interval            : {j['period_ms']:.4f} ms expected")
        L.append(f"  worst deviation         : {j['max_abs_deviation_ms_excluding_gaps']:.3f} ms "
                 f"(excluding gaps; {j['max_abs_deviation_ms']:.3f} ms including them)")
        L.append(f"  99th percentile / sd    : {j['p99_abs_deviation_ms']:.3f} ms / {j['sd_ms']:.3f} ms")
        L.append(f"  constant-rate video OK  : {'yes' if res['cfr_ok'] else 'NO - see below'}")
    if len(res["segments"]) > 1 or res["segments"]:
        L.append("")
        L.append("segments (one per uninterrupted run of the camera clock):")
        for s in res["segments"]:
            L.append(f"  [{s['segment']}] {s['frames']:,} frames"
                     + (f", {s.get('duration_s', 0):.3f} s, {s.get('measured_fps', float('nan')):.6f} fps, "
                        f"dt {s.get('dt_ms_min', 0):.3f}..{s.get('dt_ms_max', 0):.3f} ms "
                        f"(median {s.get('dt_ms_median', 0):.3f})" if "duration_s" in s else ""))
            if "first_utc" in s:
                L.append(f"       {s['first_utc']}  ->  {s['last_utc']}")
    if res["gaps"]:
        L.append("")
        L.append(f"frame drops ({len(res['gaps'])} place(s), {res['frames_missing']} frame(s)):")
        for g in res["gaps"][:50]:
            L.append(f"  after FrameID {g['after_frame_id']} -> {g['next_frame_id']}: "
                     f"{g['missing']} missing  [{g['chunk']}]"
                     + (f"  {g['utc']}" if g.get("utc") else ""))
        if len(res["gaps"]) > 50:
            L.append(f"  ... and {len(res['gaps']) - 50} more (see timing_report.json)")
    if res["problems"]:
        L.append("")
        L.append("WHAT TO KNOW:")
        for p in res["problems"]:
            L.append(f"  - {p}")
    else:
        L.append("")
        L.append("No drops, no clock breaks, frame times on a constant grid.")
    L.append("")
    L.append("The per-frame table is the authority: frame_time_ns / frame_time_utc in the")
    L.append("metadata CSV. The video's own frame times are a regular grid at the MEASURED")
    L.append("rate; where this report says the capture was not constant-rate, use the CSV")
    L.append("(or apply the v2 timestamp file with mkvmerge) instead of the video's clock.")
    return "\n".join(L) + "\n"


def real_timestamps_readme(root: Path, res: dict) -> str:
    """Left in the recording folder when the capture was not constant-rate, so
    whoever analyses the video a year from now knows the video's own clock is
    an approximation and where the exact times are."""
    name = Path(root).name
    ts = res.get("timestamps_v2_file") or f"{name}_timestamps_v2.txt"
    video = (res.get("video_file") or "the joined video file")
    return f"""REAL FRAME TIMES - {name}
{'=' * (18 + len(name))}

This recording was NOT captured at a constant frame rate:

{chr(10).join('  - ' + p for p in (res.get('problems') or ['see timing_report.txt']))}

The video file's own clock is a REGULAR GRID at {res.get('measured_fps') or 0:.6f} frames per
second (the rate the camera's clock actually ran at, which is why it is not
exactly the nominal rate). A regular grid cannot express a dropped frame or a
camera reconnect, so for those places the video's clock is approximate.

The exact time of every single frame is recorded, twice:

  1. {name}_metadata.csv
       frame_time_ns  / frame_time_utc   <- THE time of each frame
       These come from the camera's own hardware timestamp, latched in the
       camera at exposure start. Windows' scheduling jitter (3-50 ms under
       load) does not affect them. This file is the authority.

  2. {ts}
       The same times as a Matroska v2 timestamp file.

To get a video whose own clock is exact frame by frame, apply (2) to the video
with MKVToolNix (https://mkvtoolnix.download). It is a lossless remux: the
picture data is copied, only the frame times are replaced.

    mkvmerge -o "{name}_realtime.mkv" --timestamps "0:{ts}" "{video}"

ffmpeg cannot do this step: its command line can only compute frame times from
a formula, not read a per-frame list, which is why the video carries the exact
measured rate and the per-frame times live beside it.

See timing_report.txt for drops, jitter and clock drift of this recording.
"""


def run_timing_report(folder: Path, fps: float | None = None) -> dict:
    """Read a finished recording's metadata and write timing_report.txt,
    timing_report.json and the Matroska v2 timestamp file beside it."""
    root = Path(folder)
    paths = metadata_csv_paths(root)
    summary = read_json(root / "recording_summary.json") or {}
    if fps is None:
        fps = float(summary.get("fps") or (summary.get("joined") or {}).get("fps") or DEFAULT_FPS)
    tab = read_frame_table(paths)
    res = analyse_frame_timing(tab, fps)
    res["metadata_files"] = [p.name for p in paths]
    res["recording"] = root.name
    ts_path = root / f"{root.name}_timestamps_v2.txt"
    res["timestamps_v2_file"] = ts_path.name if write_timestamps_v2(ts_path, tab) else None
    joined = summary.get("joined") or {}
    res["video_file"] = joined.get("file")
    res["video_frame_rate"] = joined.get("video_frame_rate")
    atomic_write_json(root / "timing_report.json", res)
    (root / "timing_report.txt").write_text(timing_report_text(root, res), encoding="utf-8")
    if res.get("timestamps_v2_file") and res.get("cfr_ok") is False:
        (root / REAL_TIMESTAMPS_FILE).write_text(real_timestamps_readme(root, res), encoding="utf-8")
    log.info(f"Timing report written: {root / 'timing_report.txt'}")
    return res


class _EncoderShutdown(Exception):
    pass


class ChunkEncoder:
    """Encodes completed RAW chunks to MKV (H.265 / H.264 / FFV1), verifies
    every frame, and joins the chunks of a finished recording into one file.

    One long-lived thread, independent of the GUI: stopping a recording
    never waits for it. ffmpeg runs at below-normal priority and is
    suspended outright while the RAW writer is under pressure."""

    def __init__(self, tools: dict, pause_fn=None, post_event=None, ask_mixed=None, mixed_policy: str = "keep"):
        """ask_mixed(job, exc) -> ('cpu' | 'gpu' | 'keep', who): asks the user
        (GUI) before a recording is mixed. Without it, mixed_policy decides:
        'console' (ask in the terminal), 'cpu', or 'keep' (keep the RAW)."""
        self.ask_mixed = ask_mixed
        self.mixed_policy = mixed_policy
        self.declined: set[str] = set()
        self.ffmpeg = tools["ffmpeg"]
        self.version_line = tools.get("ffmpeg_version") or ""
        self._timing_table = None      # frame-timing columns, held only across one join
        vt = tools.get("version_tuple")
        self.fps_mode_args = (["-vsync", "passthrough"] if (vt and vt < (5, 1))
                              else ["-fps_mode", "passthrough"])
        # All cores: ffmpeg runs below normal priority, so the recorder's own
        # (high-priority) threads still win the CPU whenever they need it.
        self.threads = max(1, os.cpu_count() or 4)
        self.pause_fn = pause_fn or (lambda: False)
        self.post = post_event or (lambda *a, **k: None)
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.known: set[str] = set()
        self.stats = EncStats()
        self.proc = None
        self.suspended = False
        self.shutdown_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="VideoEncoder", daemon=True)
        self.thread.start()

    # ---------------- public -------------------------------------------------

    @staticmethod
    def _key(p) -> str:
        if isinstance(p, JoinJob):
            return "join:" + str(Path(p.root).resolve()).lower()
        if isinstance(p, ChunkJob):
            p = p.raw_path
        return str(Path(p).resolve()).lower()

    def submit(self, job: ChunkJob) -> bool:
        key = self._key(job)
        with self.lock:
            if key in self.known:
                return False
            self.known.add(key)
        self.q.put(job)
        return True

    def submit_join(self, root: Path) -> bool:
        """Queue a join of this recording, if it looks complete. The join
        itself re-checks everything when it runs."""
        try:
            ok, _why = join_precheck(Path(root))
        except Exception:
            ok = False
        return self.submit(JoinJob(Path(root))) if ok else False

    def pending(self) -> int:
        with self.lock:
            return len(self.known)

    def snapshot(self) -> EncStats:
        with self.lock:
            return EncStats(**asdict(self.stats))

    def shutdown(self, kill=True, timeout=5.0):
        self.shutdown_event.set()
        with self.lock:
            p = self.proc
        if p is not None and kill:
            self._kill(p)
        self.thread.join(timeout=timeout)

    # ---------------- worker -------------------------------------------------

    def _set_state(self, state, current=None):
        with self.lock:
            self.stats.state = state
            if current is not None:
                self.stats.current = current

    def _run(self):
        while not self.shutdown_event.is_set():
            try:
                job = self.q.get(timeout=0.5)
            except queue.Empty:
                if not self.pending():
                    self._set_state("idle", "")
                continue
            if job.not_before > time.monotonic():
                self.q.put(job)
                time.sleep(0.2)
                continue

            key = self._key(job)
            if isinstance(job, JoinJob):
                try:
                    self._join(job.root)
                except _EncoderShutdown:
                    log.warning(f"Encoder stopped while joining {job.root.name}; the chunks are kept "
                                "and joined at the next start.")
                    break
                except Exception as exc:
                    with self.lock:
                        self.stats.join_errors += 1
                    log.error(f"JOIN FAILED {job.root.name}: {exc}. The verified chunks are kept.")
                finally:
                    with self.lock:
                        self.known.discard(key)
                    self._set_state(self.stats.state, "")
                continue
            done = True
            try:
                self._wait_for_resources(job)
                self._process(job)
            except _EncoderShutdown:
                log.warning(f"Encoder stopped during {job.stem}; RAW kept for RECOVER.")
                break
            except Exception as exc:
                with self.lock:
                    self.stats.video_errors += 1
                log.error(f"VIDEO ERROR {job.stem} ({'GPU ' + job.encoder if is_gpu_encoder(job.encoder) else 'attempt ' + str(job.attempt) + '/' + str(ENCODE_MAX_ATTEMPTS)}): {exc}")
                self._write_error_manifest(job, exc)
                try:
                    requeued = self._after_failure(job, exc)
                except _EncoderShutdown:
                    log.warning(f"Encoder stopped during {job.stem}; RAW kept for RECOVER.")
                    break
                if requeued:
                    done = False
                    self.q.put(job)
                else:
                    log.critical(f"{job.stem}: giving up; RAW chunk RETAINED: {job.raw_path}")
                    self.post("video_error", stem=job.stem)
            finally:
                if done:
                    with self.lock:
                        self.known.discard(key)
                self._set_state(self.stats.state, "")
        self._set_state("stopped", "")

    def _check_shutdown(self, proc=None):
        if self.shutdown_event.is_set():
            if proc is not None:
                self._kill(proc)
            raise _EncoderShutdown()

    # ---------------- GPU failure -> mixed recording (asked first) -----------

    def _after_failure(self, job: ChunkJob, exc) -> bool:
        """Decide what happens to a chunk whose encode/verify failed. True =
        requeued. A GPU chunk is first retried on the GPU (driver resets are
        often short); then the user is ASKED before the recording is mixed
        (GPU chunks + CPU chunks)."""
        if not job.raw_path.exists():
            return False
        job.recovery = True            # retry with byte-for-byte RAW comparison
        job.not_before = time.monotonic() + ENCODE_RETRY_DELAY_S
        if not is_gpu_encoder(job.encoder):
            if job.attempt < ENCODE_MAX_ATTEMPTS:
                job.attempt += 1
                log.warning(f"{job.stem}: retrying in {ENCODE_RETRY_DELAY_S:.0f} s with full RAW comparison.")
                return True
            return False
        job.gpu_failures += 1
        if job.gpu_failures == 1:
            log.warning(f"{job.stem}: GPU encoder {job.encoder} failed; trying the GPU once more in "
                        f"{ENCODE_RETRY_DELAY_S:.0f} s.")
            return True
        fb = self._session_fallback(job.final_dir)
        if fb:
            decision, who = "cpu", fb.get("approved_by", "earlier decision")
        else:
            decision, who = self._decide_mixed(job, exc)
        if decision == "gpu":
            job.gpu_failures = 1        # one more failure asks again
            log.warning(f"{job.stem}: trying the GPU again ({who}).")
            return True
        if decision == "cpu":
            if not fb:
                fb = self._record_fallback(job, who, str(exc))
            self._apply_fallback(job, fb)
            job.attempt = 1
            return True
        with self.lock:
            self.declined.add(self._key(job.final_dir))
        log.critical(f"{job.stem}: GPU failed and switching to the CPU was declined ({who}). The RAW is "
                     "KEPT; finish it later with 'Finish unfinished videos...' (on a PC where this GPU works, "
                     "or choose the CPU then).")
        return False

    def _decide_mixed(self, job: ChunkJob, exc) -> tuple[str, str]:
        """('cpu' | 'gpu' | 'keep', who decided)."""
        with self.lock:
            if self._key(job.final_dir) in self.declined:
                return "keep", "declined earlier for this recording"
        if self.ask_mixed is not None:
            self._set_state(f"WAITING FOR YOUR ANSWER: GPU failed ({job.stem})", job.stem)
            ans = self.ask_mixed(job, exc)
            self._check_shutdown()
            return ans
        if self.mixed_policy == "console" and sys.stdin is not None and sys.stdin.isatty():
            print(f"\nGPU encoder {job.encoder} failed for {job.final_dir.name}/{job.stem}: {exc}\n"
                  "  c = encode the rest of this recording on the CPU (merged video tagged MIXED-ENCODERS)\n"
                  "  g = try the GPU again\n"
                  "  k = keep the RAW, decide later", flush=True)
            while True:
                a = input("c / g / k ? ").strip().lower()[:1]
                if a in ("c", "g", "k"):
                    return {"c": "cpu", "g": "gpu", "k": "keep"}[a], "user (console)"
        if self.mixed_policy == "cpu":
            return "cpu", "--mixed cpu"
        return "keep", "no one to ask (use --mixed cpu to allow)"

    def _session_fallback(self, root: Path) -> dict | None:
        sess = read_json(Path(root) / "session.json") or {}
        fb = sess.get("encoder_fallback")
        return fb if isinstance(fb, dict) and fb.get("encoder") else None

    def _record_fallback(self, job: ChunkJob, who: str, reason: str) -> dict:
        """Remember in session.json that this recording continues on the CPU
        (so the rest of it, and a later recovery, do the same), and why."""
        cpu = CODECS[job.codec]["lib"]
        lines = [x.strip() for x in str(reason).splitlines() if x.strip()]
        best = ([x for x in lines if re.search(r"could not open|not supported|no device|cannot load|"
                                                 r"no capable|out of memory", x, re.I)]
                or [x for x in lines if re.search(r"error|failed", x, re.I) and "Terminating thread" not in x]
                or lines[-1:] or [""])
        reason = re.sub(r"\[[^\]]*@ [0-9a-fx]+\]\s*", "", best[0])
        fb = {
            "from_chunk": job.stem,
            "gpu_encoder": job.encoder,
            "encoder": cpu,
            "preset": choose_preset(job.codec, job.width, job.height, job.fps, saved_speed_table())[0],
            "crf": float(CODECS[job.codec]["crf"]),
            "approved_by": who,
            "reason": reason[:500],
            "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        p = job.final_dir / "session.json"
        sess = read_json(p) or {}
        sess["encoder_fallback"] = fb
        try:
            atomic_write_json(p, sess)
        except OSError as exc2:
            log.error(f"Could not write the CPU fallback into {p}: {exc2}")
        log.warning(f"{job.final_dir.name}: GPU encoder {job.encoder} failed at {job.stem}; the rest of this "
                    f"recording is encoded on the CPU ({cpu}, approved by: {who}). The merged video will be "
                    "tagged MIXED-ENCODERS. Nothing is lost.")
        self.post("mixed_encoders", root=str(job.final_dir), stem=job.stem, who=who)
        return fb

    @staticmethod
    def _apply_fallback(job: ChunkJob, fb: dict):
        job.encoder, job.preset, job.crf = fb["encoder"], fb["preset"], float(fb["crf"])

    def _wait_for_resources(self, job: ChunkJob):
        while True:
            self._check_shutdown()
            if self.pause_fn():
                self._set_state("waiting: RAW writer has priority", job.stem)
                time.sleep(0.5)
                continue
            raw_size = job.raw_path.stat().st_size
            free = shutil.disk_usage(job.final_dir if job.final_dir.exists() else job.staging_dir).free
            with self.lock:
                ratio = est_ratio(job.codec, self.stats)
            need = raw_size * ratio * 1.5 + DISK_RESERVE_BYTES / 2
            if free < need:
                self._set_state("waiting: disk space", job.stem)
                RL.log("enc_space", logging.CRITICAL,
                       f"Encoder waiting: {gb(free):.1f} GB free, ~{gb(need):.1f} GB needed to "
                       f"encode {job.stem}. FREE DISK SPACE.", 30)
                time.sleep(2.0)
                continue
            return

    def _spawn(self, cmd, stdout, stderr):
        flags = (CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS) if IS_WINDOWS else 0
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=stdout,
                                stderr=stderr, creationflags=flags)
        win_bind_child_lifetime(proc)
        with self.lock:
            self.proc = proc
            self.suspended = False
        return proc

    def _release_proc(self, proc):
        with self.lock:
            if self.suspended:
                win_resume(proc)
                self.suspended = False
            if self.proc is proc:
                self.proc = None

    def _kill(self, proc):
        try:
            if self.suspended:
                win_resume(proc)
            proc.kill()
        except Exception:
            pass

    def _pause_control(self, proc) -> bool:
        want = self.pause_fn()
        if want and not self.suspended:
            if win_suspend(proc):
                self.suspended = True
                self._set_state("paused: RAW writer has priority")
                RL.log("enc_pause", logging.INFO, "Encoder paused: RAW writer needs the disk.", 30)
        elif not want and self.suspended:
            win_resume(proc)
            self.suspended = False
        return self.suspended

    def _process(self, job: ChunkJob):
        fb = job.frame_bytes
        prof = CODECS[job.codec]
        raw_size = job.raw_path.stat().st_size
        n, tail = divmod(raw_size, fb)
        mode = "raw" if job.recovery else "csv"
        if not prof["lossless"]:
            mode = "quality"        # always against the RAW: pixels + RAW MD5
        if job.frame_count is not None and (job.frame_count != n or tail):
            log.warning(f"{job.stem}: RAW size {raw_size} != {job.frame_count} x {fb}; "
                        f"using {n} complete frames with RAW comparison.")
            mode = "raw" if prof["lossless"] else "quality"
        if tail:
            log.warning(f"{job.stem}: ignoring {tail} trailing bytes (incomplete last frame "
                        "from an interrupted write).")
        if n == 0:
            raise RuntimeError("RAW chunk contains no complete frame")

        staging_csv = job.staging_dir / f"{job.stem}_metadata.csv"
        final_csv = job.final_dir / f"{job.stem}_metadata.csv"
        staging_info = job.staging_dir / f"{job.stem}_info.json"
        final_info = job.final_dir / f"{job.stem}_info.json"
        md5s = load_csv_md5s([staging_csv, final_csv])
        info = read_json(staging_info) or read_json(final_info) or {}

        job.final_dir.mkdir(parents=True, exist_ok=True)
        out = job.final_dir / f"{job.stem}.mkv"
        tmp = job.final_dir / f"{job.stem}.mkv.partial"
        ff_log = job.staging_dir / f"{job.stem}_ffmpeg.log"
        tmp.unlink(missing_ok=True)

        job.encoder = job.encoder or prof["lib"]
        if is_gpu_encoder(job.encoder):
            fallback = self._session_fallback(job.final_dir)
            if fallback:      # the user already moved this recording to the CPU
                self._apply_fallback(job, fallback)
        enc_args = encoder_args(job.codec, job.preset, job.crf, job.width, job.height, job.encoder)
        try:
            self._set_state(f"encoding {job.stem} ({prof['name']}"
                            f"{', GPU' if is_gpu_encoder(job.encoder) else ''})", job.stem)
            t0 = time.monotonic()
            cmd = [
                self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "gray",
                "-video_size", f"{job.width}x{job.height}",
                "-framerate", f"{job.fps:.6f}",
                "-i", str(job.raw_path),
                "-frames:v", str(n),
                "-map", "0:v:0", "-an", "-sn", "-dn",
                *self.fps_mode_args,
                *enc_args,
                "-threads", str(self.threads),
                # A chunk keeps the nominal 1/fps grid: it is encoded while the
                # recording is still running, so the rate the camera really ran
                # at is not known yet, and the stream-copy join below can only
                # be proven packet for packet if nothing here is clever. Its
                # frame times are Matroska's 1 ms ticks (ffmpeg's matroska
                # muxer takes no timescale option); the join puts the real
                # times in, in microseconds.
                "-f", "matroska", str(tmp),
            ]
            self._run_to_end(cmd, ff_log)
            enc_s = time.monotonic() - t0
            if not tmp.exists() or tmp.stat().st_size == 0:
                raise RuntimeError("ffmpeg produced no output")

            self._set_state(f"verifying {job.stem}", job.stem)
            t1 = time.monotonic()
            raw_vs_csv, n_md5, n_raw, quality, decoded = self._verify(job, tmp, n, md5s, mode, ff_log)
            ver_s = time.monotonic() - t1

            # The MKV must be on the platter before the RAW may go.
            fsync_file(tmp)
            os.replace(tmp, out)
            dpath = job.final_dir / f"{job.stem}{DECODED_MD5_SUFFIX}"
            dtmp = dpath.with_name(dpath.name + ".partial")
            dtmp.write_text("".join(f"{m}\n" for m in decoded), encoding="ascii")
            os.replace(dtmp, dpath)
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            raise

        mkv_bytes = out.stat().st_size
        ratio = mkv_bytes / float(n * fb)
        retain_raw = bool(raw_vs_csv)
        ch = info.setdefault("chunk", {})
        ch.update({
            "status": "verified" if not retain_raw else "verified_raw_differs_from_acquisition",
            "verified_frames": n,
            "mkv": out.name,
            "mkv_bytes": mkv_bytes,
            "raw_bytes_encoded": n * fb,
            "raw_trailing_bytes_ignored": tail,
            "compression_ratio": ratio,
            "codec": job.codec,
            "encoder": job.encoder,
            "preset": job.preset,
            "crf": job.crf,
        })
        if prof["lossless"]:
            method = ("decode FFV1 (fps_mode passthrough) and compare every frame: MD5 recorded "
                      "at acquisition, or byte-for-byte against the RAW chunk; exact frame count")
        else:
            method = (f"decode {prof['name']} (fps_mode passthrough), exact frame count; every RAW "
                      "frame's MD5 compared with the MD5 recorded at acquisition; every decoded frame "
                      f"compared with its RAW frame: PSNR >= {MIN_FRAME_PSNR_DB:g} dB and "
                      f"|mean bias| <= {MAX_MEAN_BIAS:g} grey levels (visually lossless, not bit-exact)")
        info["verification"] = {
            "method": method,
            "mode": mode,
            "frames": n,
            "frames_checked_against_acquisition_md5": n_md5,
            "frames_checked_against_raw_bytes": n_raw,
            "raw_frames_differing_from_acquisition_md5": raw_vs_csv[:1000],
            "raw_retained": retain_raw,
            "codec": job.codec,
            "encoder": job.encoder,
            "lossless": prof["lossless"],
            **({"quality": quality} if quality else {}),
            "ffmpeg": self.version_line,
            "encoder_args": enc_args,
            "encode_seconds": round(enc_s, 2),
            "verify_seconds": round(ver_s, 2),
            "verified_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "attempt": job.attempt,
        }
        atomic_write_json(final_info, info)
        if staging_csv.exists() and staging_csv != final_csv:
            os.replace(staging_csv, final_csv)

        if retain_raw:
            with self.lock:
                self.stats.raw_retained_corrupt += 1
            log.critical(
                f"{job.stem}: the MKV matches the RAW file, but {len(raw_vs_csv)} RAW "
                f"frame(s) differ from the MD5 taken at acquisition (disk corruption / power "
                f"loss?). RAW RETAINED for inspection: {job.raw_path}"
            )
        else:
            job.raw_path.unlink()
            if staging_info != final_info:
                staging_info.unlink(missing_ok=True)
            try:
                if ff_log.exists() and ff_log.parent != job.final_dir:
                    if not re.search(rb"\n[^#]", b"\n" + ff_log.read_bytes()):
                        ff_log.unlink()   # only our own '#' command lines: nothing to keep
                    else:
                        os.replace(ff_log, job.final_dir / ff_log.name)
            except OSError:
                pass

        with self.lock:
            self.stats.verified_chunks += 1
            self.stats.raw_deleted += 0 if retain_raw else 1
            self.stats.encoded_bytes += mkv_bytes
            old = self.stats.ratios.get(job.codec)
            self.stats.ratios[job.codec] = ratio if old is None else 0.7 * old + 0.3 * ratio
            self.stats.last_encode_fps = n / max(enc_s, 1e-6)
        q = (f" | PSNR min {quality['psnr_min_db']:.1f} dB, mean {quality['psnr_mean_db']:.1f} dB"
             if quality else " | bit-exact")
        log.info(
            f"VERIFIED {job.stem}: {n:,} frames -> {mib(mkv_bytes):,.1f} MiB {prof['name']}"
            f"{' (GPU ' + job.encoder + ')' if is_gpu_encoder(job.encoder) else ''} "
            f"({ratio:.2%} of RAW){q} | encode {enc_s:.0f} s, verify {ver_s:.0f} s | "
            f"{'RAW RETAINED' if retain_raw else 'RAW deleted'}"
        )
        if job.staging_dir.name == STAGING_DIRNAME and not (job.staging_dir / ACTIVE_MARKER).exists():
            try:
                job.staging_dir.rmdir()   # only succeeds when empty
            except OSError:
                pass
        if not retain_raw:
            self.submit_join(job.final_dir)     # no-op until the whole recording is verified

    def _run_to_end(self, cmd, ff_log: Path):
        with open(ff_log, "ab") as lf:
            lf.write(f"# {datetime.now().isoformat(timespec='seconds')} {' '.join(cmd)}\n".encode())
            lf.flush()
            proc = self._spawn(cmd, stdout=subprocess.DEVNULL, stderr=lf)
            try:
                while proc.poll() is None:
                    self._pause_control(proc)
                    self._check_shutdown(proc)
                    time.sleep(0.2)
            finally:
                self._release_proc(proc)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg exit code {proc.returncode}: {tail_text(ff_log)}")

    def _verify(self, job: ChunkJob, video: Path, n: int, md5s: dict, mode: str, ff_log: Path):
        fb = job.frame_bytes
        cmd = [
            self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
            "-threads", str(self.threads),
            "-i", str(video), "-map", "0:v:0", *self.fps_mode_args,
            "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
        ]
        buf = bytearray(fb)
        mv = memoryview(buf)
        rbuf = bytearray(fb)
        rmv = memoryview(rbuf)
        raw_vs_csv = []
        n_md5 = n_raw = 0
        failure = None
        raw_f = None
        quality = None
        decoded = []        # MD5 of every DECODED frame (proves later joins frame by frame)
        q_min, q_sum, q_worst, q_maxabs, q_bias = 999.0, 0.0, -1, 0, 0.0
        with open(ff_log, "ab") as lf:
            lf.write(f"# {datetime.now().isoformat(timespec='seconds')} {' '.join(cmd)}\n".encode())
            lf.flush()
            proc = self._spawn(cmd, stdout=subprocess.PIPE, stderr=lf)
            try:
                for i in range(n):
                    if i % 16 == 0:
                        while self._pause_control(proc):
                            self._check_shutdown(proc)
                            time.sleep(0.2)
                        self._check_shutdown(proc)
                    if read_exact(proc.stdout, mv) != fb:
                        failure = f"decoded video ended early at frame {i} of {n}"
                        break
                    dmd5 = hashlib.md5(buf, usedforsecurity=False).hexdigest()
                    decoded.append(dmd5)
                    if mode == "quality":
                        # Visually lossless: the RAW must be what the camera sent (MD5)
                        # and the decoded frame must be close to it.
                        if raw_f is None:
                            raw_f = open(job.raw_path, "rb")
                        raw_f.seek(i * fb)
                        if read_exact(raw_f, rmv) != fb:
                            failure = f"RAW ended early at frame {i}"
                            break
                        n_raw += 1
                        acq = md5s.get(i)
                        if acq is not None:
                            if hashlib.md5(rbuf, usedforsecurity=False).hexdigest() != acq:
                                raw_vs_csv.append(i)
                            else:
                                n_md5 += 1
                        psnr, bias, maxabs = frame_quality(mv, rmv)
                        q_sum += psnr
                        if psnr < q_min:
                            q_min, q_worst = psnr, i
                        q_maxabs = max(q_maxabs, maxabs)
                        if abs(bias) > abs(q_bias):
                            q_bias = bias
                        if psnr < MIN_FRAME_PSNR_DB:
                            failure = (f"frame {i}: PSNR {psnr:.1f} dB is below the minimum "
                                       f"{MIN_FRAME_PSNR_DB:g} dB")
                            break
                        if abs(bias) > MAX_MEAN_BIAS:
                            failure = (f"frame {i}: decoded brightness differs from the RAW by "
                                       f"{bias:+.2f} grey levels on average (max {MAX_MEAN_BIAS:g})")
                            break
                        continue
                    expected = md5s.get(i) if mode == "csv" else None
                    if expected is not None:
                        if dmd5 != expected:
                            failure = f"frame {i}: decoded MD5 differs from the MD5 taken at acquisition"
                            break
                        n_md5 += 1
                    else:
                        if raw_f is None:
                            raw_f = open(job.raw_path, "rb")
                        raw_f.seek(i * fb)
                        if read_exact(raw_f, rmv) != fb:
                            failure = f"RAW ended early at frame {i}"
                            break
                        if buf != rbuf:
                            failure = f"frame {i}: decoded pixels differ from the RAW chunk"
                            break
                        n_raw += 1
                        acq = md5s.get(i)
                        if acq is not None and hashlib.md5(rbuf, usedforsecurity=False).hexdigest() != acq:
                            raw_vs_csv.append(i)
                if failure is None and proc.stdout.read(1):
                    failure = f"decoded video has MORE than {n} frames"
            finally:
                if raw_f is not None:
                    raw_f.close()
                if failure is not None or self.shutdown_event.is_set():
                    self._kill(proc)
                try:
                    proc.stdout.close()
                except Exception:
                    pass
                rc = proc.wait()
                self._release_proc(proc)
        if failure:
            raise RuntimeError("VERIFICATION FAILED: " + failure)
        if rc != 0:
            raise RuntimeError(f"ffmpeg decode exit code {rc}: {tail_text(ff_log)}")
        if mode == "quality":
            quality = {
                "psnr_min_db": round(q_min, 2),
                "psnr_mean_db": round(q_sum / max(n, 1), 2),
                "worst_frame": q_worst,
                "max_abs_error": q_maxabs,
                "max_mean_bias": round(q_bias, 3),
                "min_psnr_required_db": MIN_FRAME_PSNR_DB,
                "max_mean_bias_allowed": MAX_MEAN_BIAS,
            }
        return raw_vs_csv, n_md5, n_raw, quality, decoded

    # ---------------- join ---------------------------------------------------

    def _packet_hashes(self, video: Path, work: Path, ff_log: Path):
        out = work / ".framemd5.tmp"
        out.unlink(missing_ok=True)
        try:
            self._run_to_end([self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                              "-i", str(video), "-map", "0:v:0", "-c", "copy",
                              "-f", "framemd5", str(out)], ff_log)
            return parse_framemd5(out)
        finally:
            out.unlink(missing_ok=True)

    def _join(self, root: Path):
        """All chunks verified + recording finished -> one file, by stream
        copy (no re-encode). Proven identical packet by packet before the
        chunk files are deleted."""
        root = Path(root)
        ok, why = join_precheck(root)
        if not ok:
            log.info(f"Join {root.name}: not now ({why}).")
            return
        summary = read_json(root / "recording_summary.json")
        if summary is None:
            summary = {"recording": root.name,
                       "note": "program ended without a summary (crash / power cut); written by the join"}
        if (summary.get("joined") or {}).get("file"):
            self._join_cleanup(root, summary["joined"])
            return

        chunks, problems = [], []
        for stem in chunk_stems(root):
            ch = (read_json(root / f"{stem}_info.json") or {}).get("chunk") or {}
            mkv = root / f"{stem}.mkv"
            if ch.get("status") != "verified":
                problems.append(f"{stem}: {ch.get('status') or 'no info'}")
            elif not mkv.exists():
                problems.append(f"{stem}.mkv missing")
            else:
                chunks.append((stem, ch, mkv))
        if problems:
            log.warning(f"Join {root.name}: NOT joined, the chunks are kept as they are "
                        f"({'; '.join(problems[:5])}).")
            return
        expected = summary.get("chunks")
        if isinstance(expected, int) and expected != len(chunks):
            log.warning(f"Join {root.name}: NOT joined: the recording closed {expected} chunk(s) but "
                        f"{len(chunks)} verified chunk video(s) exist. The chunks are kept.")
            return
        geo = {(c.get("width"), c.get("height"), c.get("codec")) for _, c, _ in chunks}
        if len(geo) != 1:
            log.warning(f"Join {root.name}: NOT joined: chunks differ in frame size or codec. The chunks are kept.")
            return
        encs = {(c.get("encoder"), c.get("preset"), c.get("crf")) for _, c, _ in chunks}
        mixed = len(encs) > 1
        fallback = self._session_fallback(root)
        if mixed and not fallback:
            log.warning(f"Join {root.name}: NOT joined: the chunks were made with different encoders and "
                        "nobody approved a mixed recording. The chunks are kept.")
            return
        codec = chunks[0][1].get("codec") or "FFV1"
        if mixed and CODECS[codec]["lossless"]:
            log.warning(f"Join {root.name}: NOT joined: FFV1 chunks with different settings. The chunks are kept.")
            return
        total = sum(int(c["verified_frames"]) for _, c, _ in chunks)
        total_bytes = sum(m.stat().st_size for _, _, m in chunks)
        need = total_bytes * (2.1 if mixed else 1.05) + DISK_RESERVE_BYTES
        free = shutil.disk_usage(root).free
        if free < need:
            log.warning(f"Join {root.name}: NOT joined now: {gb(free):.1f} GB free, joining needs "
                        f"~{gb(need):.1f} GB. The chunks are kept; it is tried again at the next start.")
            return

        fps = float(chunks[0][1].get("fps") or DEFAULT_FPS)
        # WHEN the real timestamps go into the video: here, at the join, and
        # nowhere earlier. A chunk is encoded while the recording is still
        # running, so its true rate is not known yet, and its presentation
        # times must stay on the nominal grid for the stream-copy join to be
        # provable packet for packet. At the join the whole session's camera
        # timestamps exist, so the frame times can be put on the rate the
        # camera actually ran at.
        #
        # HOW: ffmpeg's CLI cannot read a per-frame timestamp list for a
        # stream copy - the setts bitstream filter only computes timestamps
        # from an expression. So the video gets the exact MEASURED rate
        # (constant, so the expression can express it: every frame's time
        # rescaled from the nominal grid to the measured one, which removes
        # the camera-vs-nominal clock drift), and the exact per-frame times go
        # beside it in the metadata CSV and in a Matroska v2 timestamp file
        # that mkvmerge can apply losslessly. _check_pts then proves the
        # joined file really sits on that grid.
        timing = self._session_timing(root, chunks, fps)
        real_fps = timing.get("measured_fps") or None
        # Ticks per frame on the measured grid, in the 1 us base the setts
        # filter is told to output in. The divisor that turns an input packet's
        # PTS back into its frame index is NOT known here: it depends on the
        # chunk container's timebase (Matroska quantises to 1 ms whatever
        # -video_track_timescale asks), so it is read from the chunks below.
        real_tick = (TIMEBASE_HZ / real_fps) if real_fps else None
        segments = self._segments(chunks)
        out = joined_path(root, codec, mixed)
        tmp = out.with_name(out.name + ".partial")
        csv_out = root / f"{root.name}_metadata.csv"
        csv_tmp = csv_out.with_name(csv_out.name + ".partial")
        lst = root / ".join_list.ffconcat"
        work = root / ".join_work"
        ff_log = root / "join_ffmpeg.log"
        comment = (f"{APP_NAME}; {total} frames at "
                   + (f"{real_fps:.6f} fps measured from the camera clock (nominal {fps:g})"
                      if real_fps else f"{fps:g} fps (nominal; no camera clock available)")
                   + "; every frame verified against the camera RAW. "
                   + ("MIXED ENCODERS: " + "; ".join(
                       f"frames {s['first_frame']}-{s['last_frame']}: {s['label']}" for s in segments)
                      if mixed else segments[0]["label"]))
        self._set_state(f"joining {root.name} ({len(chunks)} chunks{', MIXED' if mixed else ''})", root.name)
        log.info(f"Joining {root.name}: {len(chunks)} chunks, {total:,} frames, "
                 f"{mib(total_bytes):,.0f} MiB -> {out.name}" + (" (MIXED ENCODERS)" if mixed else ""))
        t0 = time.monotonic()
        try:
            tmp.unlink(missing_ok=True)
            fmt = "mp4" if out.suffix == ".mp4" else "matroska"
            if not mixed:
                # 1. what every chunk holds, packet by packet
                want, extradata = [], set()
                for stem, ch, mkv in chunks:
                    self._check_shutdown()
                    hs, ed, _, tb_in = self._packet_hashes(mkv, root, ff_log)
                    if len(hs) != int(ch["verified_frames"]):
                        raise RuntimeError(f"{stem}: {len(hs)} packets but {ch['verified_frames']} frames verified")
                    want += hs
                    extradata.add(ed)
                if len(extradata) != 1:
                    raise RuntimeError("the chunks' codec headers differ; they cannot be joined by stream copy")
                # 2. stream copy into one file. auto_convert 0: the concat demuxer must
                # not rewrite packets (it would put the H.264 header into keyframes).
                lst.write_text("ffconcat version 1.0\n" + "".join(f"file '{m.name}'\n" for _, _, m in chunks),
                               encoding="utf-8")
                cmd = [self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                       "-f", "concat", "-safe", "0", "-auto_convert", "0", "-i", str(lst),
                       "-map", "0:v:0", "-c", "copy", "-metadata", f"comment={comment}",
                       "-video_track_timescale", str(TIMEBASE_HZ)]
                in_tick = (tb_in / fps) if tb_in else 0.0
                if real_tick is not None and in_tick > 0:
                    # Put every frame time on the rate the camera really ran
                    # at. round(PTS/in_tick) is the frame's own position on the
                    # nominal grid it was encoded on, taken from the packet's
                    # PTS and not from a packet counter: with B-frames the
                    # packets arrive in decode order, so counting them would
                    # scramble the times. time_base makes the filter emit the
                    # new times in microseconds instead of the chunks' 1 ms.
                    cmd += ["-bsf:v",
                            f"setts=time_base=1/{TIMEBASE_HZ}:"
                            f"pts=round(round(PTS/{in_tick:.9f})*{real_tick:.9f}):"
                            f"dts=round(round(DTS/{in_tick:.9f})*{real_tick:.9f}):"
                            f"duration=round({real_tick:.9f})"]
                elif real_tick is not None:
                    log.warning(f"Join {root.name}: the chunks report no timebase; the joined file keeps "
                                f"the nominal {fps:g} fps instead of the measured "
                                f"{real_fps:.6f} fps. The exact frame times are in the metadata CSV.")
                    real_tick = None
                if codec == "H265":
                    cmd += ["-tag:v", "hvc1"]          # what Windows / Apple players expect in MP4
                if fmt == "mp4":
                    cmd += ["-movflags", "+faststart"]
                cmd += ["-f", fmt, str(tmp)]
                self._set_state(f"joining {root.name}: copying", root.name)
                self._run_to_end(cmd, ff_log)
                # 3. the joined file must hold exactly the same packets, in order
                self._set_state(f"joining {root.name}: checking", root.name)
                got, ed, pts, tb_out = self._packet_hashes(tmp, root, ff_log)
                if len(got) != total:
                    raise RuntimeError(f"joined file has {len(got)} frames, expected {total}")
                if got != want:
                    i = next(k for k, (a, b) in enumerate(zip(got, want)) if a != b)
                    raise RuntimeError(f"joined file differs from the chunks at frame {i}")
                if not ed:
                    raise RuntimeError("joined file has no codec header")
                # In the JOINED file's own timebase, whatever the muxer made of
                # it (Matroska re-quantises to 1 ms; MP4 keeps the timescale).
                self._check_pts(pts, exact_tick=(tb_out / real_fps) if (real_fps and tb_out) else None)
                method = ("stream copy (no re-encode) of the verified chunks; every packet hash of the "
                          "joined file equals the chunks' packet hashes in order; identical codec headers; "
                          "one evenly spaced presentation time per frame"
                          + (f", at the frame rate measured from the camera's own clock "
                             f"({real_fps:.6f} fps)" if real_fps else ""))
            else:
                # MIXED: the chunks carry different codec headers. Each chunk is put
                # in Annex-B form with ITS OWN headers in front of every keyframe
                # (stream copy, no re-encode), joined, and every frame time is put
                # on the exact 1/fps grid. Proven by decoding the whole joined file:
                # every decoded frame must equal the frame verified in its chunk.
                work.mkdir(exist_ok=True)
                bsf = "hevc_mp4toannexb" if codec == "H265" else "h264_mp4toannexb"
                ts_files = []
                for stem, ch, mkv in chunks:
                    self._check_shutdown()
                    self._set_state(f"joining {root.name}: preparing {stem}", root.name)
                    ts = work / f"{stem}.ts"
                    self._run_to_end([self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                                      "-i", str(mkv), "-map", "0:v:0", "-c", "copy", "-bsf:v", bsf,
                                      "-f", "mpegts", str(ts)], ff_log)
                    ts_files.append(ts)
                lst.write_text("ffconcat version 1.0\n" + "".join(f"file '{work.name}/{t.name}'\n" for t in ts_files),
                               encoding="utf-8")
                # 90 kHz: the timebase of the MPEG-TS the mixed path goes
                # through. Snapped to the measured rate where the camera clock
                # gave one, so the joined file does not drift either.
                in_tick = 90000.0 / fps
                tick = 90000.0 / (real_fps or fps)
                snap = (f"setts=pts=round(round(PTS/{in_tick:.6f})*{tick:.6f}):"
                        f"dts=round(round(DTS/{in_tick:.6f})*{tick:.6f}):duration=round({tick:.6f})")
                cmd = [self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                       "-f", "concat", "-safe", "0", "-i", str(lst), "-map", "0:v:0", "-c", "copy",
                       "-bsf:v", snap, "-video_track_timescale", "90000",
                       # in-band headers that change inside the stream: hev1 / avc3
                       "-tag:v", "hev1" if codec == "H265" else "avc3",
                       "-metadata", f"comment={comment}", "-metadata", "title=MIXED ENCODERS - see comment",
                       "-movflags", "+faststart", "-f", "mp4", str(tmp)]
                self._set_state(f"joining {root.name}: copying", root.name)
                self._run_to_end(cmd, ff_log)
                self._set_state(f"joining {root.name}: decoding every frame to check", root.name)
                want = []
                for stem, ch, mkv in chunks:
                    want += self._decoded_md5s(root, stem, mkv, int(ch["verified_frames"]), ff_log)
                got, _ed, _, _tb = self._frame_md5s(tmp, root, ff_log)
                if len(got) != total:
                    raise RuntimeError(f"joined file decodes to {len(got)} frames, expected {total}")
                if got != want:
                    i = next(k for k, (a, b) in enumerate(zip(got, want)) if a != b)
                    raise RuntimeError(f"joined file decodes differently from the verified chunks at frame {i}")
                _h, _e, pts, tb_out = self._packet_hashes(tmp, root, ff_log)
                self._check_pts(pts, exact_tick=(tb_out / (real_fps or fps)) if tb_out else tick)
                method = ("MIXED ENCODERS: stream copy (no re-encode) of the verified chunks, each with its "
                          "own codec headers in-band; frame times on the exact grid of the frame rate "
                          + (f"measured from the camera clock ({real_fps:.6f} fps)" if real_fps
                             else f"set for the recording ({fps:g} fps)")
                          + "; the whole joined file decoded and every frame's MD5 equal to the frame "
                            "verified in its chunk")

            # 4. one metadata CSV for the whole recording
            rows = self._write_merged_csv(root, chunks, csv_tmp)

            fsync_file(tmp)
            os.replace(tmp, out)
            os.replace(csv_tmp, csv_out)
        except BaseException:
            for p in (tmp, csv_tmp):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
            raise
        finally:
            lst.unlink(missing_ok=True)
            shutil.rmtree(work, ignore_errors=True)

        joined = {
            "file": out.name,
            "metadata_csv": csv_out.name,
            "codec": codec,
            "frames": total,
            "fps": fps,
            "measured_fps": real_fps,
            "video_frame_rate": real_fps or fps,
            **self._write_timing_outputs(root, timing, fps),
            "metadata_rows": rows,
            "bytes": out.stat().st_size,
            "chunks": [s for s, _, _ in chunks],
            "mixed_encoders": mixed,
            "segments": segments,
            "method": method,
            "ffmpeg": self.version_line,
            "seconds": round(time.monotonic() - t0, 1),
            "joined_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        if mixed:
            joined["mixed_approved_by"] = fallback.get("approved_by")
            joined["mixed_reason"] = fallback.get("reason")
            joined["warning_file"] = MIXED_WARNING_FILE
            self._write_mixed_warning(root, joined, fallback)
        summary["joined"] = joined
        atomic_write_json(root / "recording_summary.json", summary)
        self._join_cleanup(root, joined)
        try:
            if ff_log.exists() and not re.search(rb"\n[^#]", b"\n" + ff_log.read_bytes()):
                ff_log.unlink()
        except OSError:
            pass
        with self.lock:
            self.stats.joined_sessions += 1
        if mixed:
            log.warning(f"JOINED {root.name} with MIXED ENCODERS: {total:,} frames -> {out.name} "
                        f"({mib(joined['bytes']):,.1f} MiB); every frame decoded and checked. Read "
                        f"'{MIXED_WARNING_FILE}' in the recording folder.")
            self.post("joined_mixed", root=str(root), file=out.name)
        else:
            log.info(f"JOINED {root.name}: {total:,} frames -> {out.name} ({mib(joined['bytes']):,.1f} MiB), "
                     f"every packet checked | chunk videos deleted | {joined['seconds']:.0f} s")

    def _session_timing(self, root: Path, chunks, fps: float) -> dict:
        """What the camera's clock says about this session, read from the
        chunk metadata CSVs before they are merged. Never raises: a joined
        video at the nominal rate is better than no joined video."""
        self._timing_table = None
        try:
            paths = [root / f"{stem}_metadata.csv" for stem, _, _ in chunks]
            tab = read_frame_table([p for p in paths if p.exists()])
            res = analyse_frame_timing(tab, fps)
            self._timing_table = tab
            if res.get("measured_fps"):
                log.info(f"Camera clock for {root.name}: measured {res['measured_fps']:.6f} fps "
                         f"({res['drift_vs_nominal_ppm']:+.0f} ppm vs the nominal {fps:g}), "
                         f"{res['frames_missing']} frame(s) missing. The joined file gets the "
                         "measured rate.")
            else:
                log.warning(f"No usable camera timestamps for {root.name}; the joined file keeps the "
                            f"nominal {fps:g} fps and its clock will drift with the camera's.")
            return res
        except Exception as exc:
            log.warning(f"Frame-timing analysis of {root.name} failed ({exc}); "
                        "joining at the nominal frame rate.")
            return {}

    def _write_timing_outputs(self, root: Path, res: dict, fps: float) -> dict:
        """timing_report.txt / .json and the Matroska v2 timestamp file, from
        the table already read for the join. Never raises."""
        out = {}
        try:
            tab = getattr(self, "_timing_table", None)
            if tab is None or not res:
                return out
            res = dict(res)
            res["recording"] = root.name
            ts_path = root / f"{root.name}_timestamps_v2.txt"
            n = write_timestamps_v2(ts_path, tab)
            res["timestamps_v2_file"] = ts_path.name if n else None
            atomic_write_json(root / "timing_report.json", res)
            (root / "timing_report.txt").write_text(timing_report_text(root, res), encoding="utf-8")
            if n and not res.get("cfr_ok", True):
                (root / REAL_TIMESTAMPS_FILE).write_text(real_timestamps_readme(root, res), encoding="utf-8")
                log.warning(f"{root.name}: the capture was NOT constant-rate "
                            f"({'; '.join(res.get('problems') or [])}). The video's own clock is a regular "
                            f"grid at {res.get('measured_fps') or fps:.6f} fps; the exact per-frame times "
                            f"are in {root.name}_metadata.csv and {ts_path.name}. "
                            f"Read '{REAL_TIMESTAMPS_FILE}'.")
            out = {"timing_report": "timing_report.json",
                   "timestamps_v2_file": res.get("timestamps_v2_file"),
                   "measured_fps": res.get("measured_fps"),
                   "drift_vs_nominal_ppm": res.get("drift_vs_nominal_ppm"),
                   "frames_missing": res.get("frames_missing"),
                   "constant_rate": res.get("cfr_ok")}
        except Exception as exc:
            log.warning(f"Could not write the timing report for {root.name}: {exc}")
        finally:
            self._timing_table = None
        return out

    @staticmethod
    def _segments(chunks) -> list[dict]:
        """Consecutive frame ranges made with the same encoder settings."""
        segs, start = [], 0
        for stem, ch, _ in chunks:
            n = int(ch["verified_frames"])
            codec = ch.get("codec") or "FFV1"
            enc = ch.get("encoder") or CODECS[codec]["lib"]
            label = encoder_label(codec, enc, ch.get("preset") or "", ch.get("crf") if ch.get("crf") is not None else 0)
            if segs and segs[-1]["label"] == label:
                segs[-1]["last_frame"] = start + n - 1
                segs[-1]["chunks"].append(stem)
            else:
                segs.append({"first_frame": start, "last_frame": start + n - 1, "encoder": enc,
                             "gpu": is_gpu_encoder(enc), "preset": ch.get("preset"), "quality": ch.get("crf"),
                             "label": label, "chunks": [stem]})
            start += n
        return segs

    def _check_pts(self, pts: list[int], exact_tick: float | None):
        sp = sorted(pts)
        if len(set(sp)) != len(sp):
            raise RuntimeError("joined file has frames with the same presentation time")
        if len(sp) < 3:
            return
        d = np.diff(np.asarray(sp, dtype=np.int64))
        if exact_tick is not None:
            if np.abs(d - exact_tick).max() > 1.0:
                raise RuntimeError(f"joined file frame times are not on the 1/fps grid "
                                   f"(steps {d.min()}..{d.max()}, expected {exact_tick:g})")
            return
        med = float(np.median(d))
        if med <= 0 or d.min() < 0.5 * med or d.max() > 1.5 * med:
            raise RuntimeError(f"joined file has irregular frame times (step {d.min()}..{d.max()}, median {med:g})")

    def _frame_md5s(self, video: Path, work: Path, ff_log: Path):
        """MD5 of every DECODED frame (as gray, like the RAW)."""
        out = work / ".framemd5_dec.tmp"
        out.unlink(missing_ok=True)
        try:
            self._run_to_end([self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                              "-threads", str(self.threads), "-i", str(video), "-map", "0:v:0",
                              *self.fps_mode_args, "-pix_fmt", "gray", "-f", "framemd5", str(out)], ff_log)
            return parse_framemd5(out)
        finally:
            out.unlink(missing_ok=True)

    def _decoded_md5s(self, root: Path, stem: str, mkv: Path, n: int, ff_log: Path) -> list[str]:
        p = root / f"{stem}{DECODED_MD5_SUFFIX}"
        if p.exists():
            got = [x.strip() for x in p.read_text(encoding="ascii").splitlines() if x.strip()]
            if len(got) == n:
                return got
        got, _e, _p, _tb = self._frame_md5s(mkv, root, ff_log)
        if len(got) != n:
            raise RuntimeError(f"{stem}: decodes to {len(got)} frames, {n} were verified")
        return got

    def _write_mixed_warning(self, root: Path, joined: dict, fallback: dict):
        lines = [
            "THIS RECORDING MIXES TWO VIDEO ENCODERS",
            "=======================================",
            "",
            f"Recording : {root.name}",
            f"Video     : {joined['file']}  ({joined['frames']} frames, {joined['fps']:g} fps)",
            "",
            "The graphics chip (GPU) stopped encoding during this recording, so the",
            "rest was encoded on the CPU. NO FRAME WAS LOST: every frame was saved first",
            "and every frame of the video was checked against the camera data.",
            "",
            "What differs between the parts: compression detail. Both are visually",
            "lossless; noise is smoothed slightly differently. For analyses that compare",
            "pixel noise or very fine texture across the boundary, treat the parts",
            "separately. Positions, shapes, brightness and timing are unaffected.",
            "",
            "Parts (frame numbers = session_frame_index in the metadata CSV):",
        ]
        for s in joined["segments"]:
            lines.append(f"  frames {s['first_frame']:>9} - {s['last_frame']:<9} {s['label']}")
        lines += [
            "",
            f"Switched at : {fallback.get('from_chunk')}  ({fallback.get('utc')})",
            f"Approved by : {fallback.get('approved_by')}",
            f"GPU error   : {fallback.get('reason')}",
            "",
            "The metadata CSV has the encoder of every frame (column 'encoder').",
        ]
        try:
            (root / MIXED_WARNING_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError as exc:
            log.error(f"Could not write {MIXED_WARNING_FILE}: {exc}")

    def _write_merged_csv(self, root: Path, chunks, out_tmp: Path) -> int:
        rows = offset = 0
        with open(out_tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(["session_frame_index", "chunk", "encoder", "encoder_quality", "decoded_md5", *CSV_HEADER])
            for stem, ch, _ in chunks:
                n = int(ch["verified_frames"])
                codec = ch.get("codec") or "FFV1"
                enc = ch.get("encoder") or CODECS[codec]["lib"]
                quality = "" if ch.get("crf") is None else f"{float(ch['crf']):g}"
                dp = root / f"{stem}{DECODED_MD5_SUFFIX}"
                dec = ([x.strip() for x in dp.read_text(encoding="ascii").splitlines() if x.strip()]
                       if dp.exists() else [])
                if len(dec) != n:
                    dec = [""] * n
                got = 0
                p = root / f"{stem}_metadata.csv"
                if p.exists():
                    with open(p, newline="", encoding="utf-8", errors="replace") as cf:
                        r = csv.reader(cf)
                        header = next(r, None) or []
                        if "chunk_frame_index" in header:
                            ix = header.index("chunk_frame_index")
                            for row in r:
                                if len(row) != len(header):
                                    continue        # torn last line after a crash
                                try:
                                    k = int(row[ix])
                                except ValueError:
                                    continue
                                if 0 <= k < n:
                                    vals = dict(zip(header, row))
                                    w.writerow([offset + k, stem, enc, quality, dec[k],
                                                *(vals.get(c, "") for c in CSV_HEADER)])
                                    got += 1
                if got != n:
                    log.warning(f"{stem}: metadata CSV has {got} rows for {n} frames "
                                "(CSV incomplete after a crash?); merged as it is.")
                offset += n
                rows += got
            f.flush()
            os.fsync(f.fileno())
        return rows

    def _join_cleanup(self, root: Path, joined: dict):
        out = root / joined["file"]
        if not out.exists() or out.stat().st_size != joined.get("bytes"):
            log.critical(f"{root.name}: joined file {out.name} is missing or has the wrong size; "
                         "the chunk videos are NOT deleted.")
            return
        for stem in joined.get("chunks", []):
            for p in (root / f"{stem}.mkv", root / f"{stem}_metadata.csv", root / f"{stem}{DECODED_MD5_SUFFIX}"):
                try:
                    p.unlink(missing_ok=True)
                except OSError as exc:
                    log.warning(f"Could not delete {p.name} after joining: {exc}")

    def _write_error_manifest(self, job: ChunkJob, exc):
        p = job.staging_dir / f"{job.stem}.VIDEO_ERROR.txt"
        try:
            with open(p, "a", encoding="utf-8") as f:
                f.write(
                    f"{datetime.now().isoformat(timespec='seconds')} attempt {job.attempt}: {exc}\n"
                    f"RAW retained: {job.raw_path}\n"
                )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Camera removal handler
# ---------------------------------------------------------------------------

if pylon is not None:
    class CameraRemovalHandler(pylon.ConfigurationEventHandler):
        def __init__(self, worker):
            super().__init__()
            self.worker = worker

        def OnCameraDeviceRemoved(self, camera):
            self.worker.device_removed.set()
            log.error("CAMERA DEVICE REMOVED (USB disconnect) - pylon removal callback.")
else:
    CameraRemovalHandler = None


# ---------------------------------------------------------------------------
# Camera worker
# ---------------------------------------------------------------------------

class CameraWorker:
    # Camera-internal counters, cumulative since power-up (polled for deltas).
    _CAM_COUNTERS = (("dropped", "BsliTransferDroppedBlockCount"),
                     ("usb_link", "BsliNumUsbLnkErrors"),
                     ("usb_phy", "BsliNumUsbPhyErrors"))

    def __init__(self, events: queue.Queue | None = None):
        self.events = events if events is not None else queue.Queue()
        self.cam_lock = threading.RLock()
        self.camera = None
        self.serial = None
        self.device_info = None
        self.removal_handler = None
        self.timestamp_frequency = None

        self.device_removed = threading.Event()
        self.stop_event = threading.Event()
        self.shutdown_event = threading.Event()
        self.first_frame = threading.Event()
        self.acq_thread = None
        self.reconnect_thread = None
        self.want_acquisition = False
        self.reconnecting = False
        self.auto_reconnect = True
        self.acq_error = ""

        self.stats = AcqStats()
        self.stats_lock = threading.Lock()
        self.received_index = 0
        self.last_block_id = None
        self.last_frame_id = None
        self.last_ts = None
        self.failed_since_good = 0
        self.last_frame_mono_ns = None
        self._pylon_last = {}
        self._cam_counter_base = {}
        self._cam_counter_t = 0.0
        self.pylon_buffers = 0
        self._ref_params = None           # (exposure, gain) every frame must match
        self._ref_grace_until = 0.0

        # Snapshot re-applied after every reconnect.
        self.settings = {
            "exposure_us": DEFAULT_EXPOSURE_US,
            "gain_db": DEFAULT_GAIN_DB,
            "fps": DEFAULT_FPS,
            "binning": (DEFAULT_BINNING, DEFAULT_BINNING),
            "binning_mode": DEFAULT_BINNING_MODE,
            "roi": None,          # None = full sensor, else (x, y, w, h)
        }
        self.width = 2048
        self.height = 1536
        self.pixel_format = "Mono8"
        self._resulting_fps = None

        self.preview_lock = threading.Lock()
        self.preview_wanted = threading.Event()
        self.preview: FramePacket | None = None
        self.grab_pending = 0

        self.record_lock = threading.Lock()
        self.session: RecordingSession | None = None
        self.recording_active = False
        self._enc_paused = False

        self.encoder: ChunkEncoder | None = None
        self.default_grab_dir = Path.cwd() / "frame_grabs"

        self.frame_grab_queue = queue.Queue(maxsize=16)
        threading.Thread(target=self._frame_grab_worker, name="FrameGrab", daemon=True).start()

    def _post(self, kind, **data):
        self.events.put((kind, data))

    # ---------------- state ------------------------------------------------

    def is_connected(self) -> bool:
        return self.camera is not None and not self.device_removed.is_set()

    def is_acquiring(self) -> bool:
        t = self.acq_thread
        return t is not None and t.is_alive()

    def is_recording(self) -> bool:
        s = self.session
        return s is not None and s.accepting

    def writer_busy(self) -> bool:
        s = self.session
        return s is not None and not s.finished.is_set()

    def snapshot_stats(self) -> AcqStats:
        with self.stats_lock:
            return AcqStats(**asdict(self.stats))

    def effective_fps(self) -> float:
        # Cached at configuration time: the GUI must never touch the camera
        # object while the reconnect thread may be destroying it.
        fps = float(self.settings["fps"])
        res = self._resulting_fps
        if res is not None and 0 < res < fps - 0.01:
            return res
        return fps

    def encoder_should_pause(self) -> bool:
        """Hysteresis on RAM-pool fill: the encoder steps aside as soon as the
        RAW writer starts falling behind, and returns once it has caught up."""
        s = self.session
        if s is None or s.finished.is_set():
            self._enc_paused = False
            return False
        if s.writer_state != "ok":
            return True
        f = s.pool.fill_fraction()
        if self._enc_paused:
            if f <= ENCODER_RESUME_POOL_FRACTION:
                self._enc_paused = False
        elif f >= ENCODER_SUSPEND_POOL_FRACTION:
            self._enc_paused = True
        return self._enc_paused

    # ---------------- camera open / close ------------------------------------

    def connect(self):
        with self.cam_lock:
            if self.is_connected():
                log.info("Camera already connected.")
                return
            self._teardown_camera()
            self._open_camera(self.serial)
            self._apply_settings()
            self.log_capabilities()

    def _open_camera(self, serial=None):
        if pylon is None:
            raise RuntimeError("pypylon is not installed in this Python environment.")
        tl = pylon.TlFactory.GetInstance()
        devices = tl.EnumerateDevices()
        if not devices:
            raise RuntimeError("No Basler camera found.")
        chosen = None
        for d in devices:
            if serial is not None:
                if d.GetSerialNumber() == serial:
                    chosen = d
                    break
            elif d.GetModelName() == CAMERA_MODEL:
                chosen = d
                break
        if chosen is None:
            names = ", ".join(f"{d.GetModelName()} ({d.GetSerialNumber()})" for d in devices)
            want = f"serial {serial}" if serial else CAMERA_MODEL
            # Don't accidentally run an experiment on a different camera.
            raise RuntimeError(f"Required camera {want} not found. Cameras seen: {names}")

        cam = pylon.InstantCamera(tl.CreateDevice(chosen))
        handler = CameraRemovalHandler(self)
        try:
            cam.RegisterConfiguration(handler, pylon.RegistrationMode_Append, pylon.Cleanup_None)
        except Exception as exc:
            log.warning(f"Camera-removal callback registration failed: {exc}")
        cam.Open()

        self.device_removed.clear()
        self.camera = cam
        self.removal_handler = handler
        self.serial = chosen.GetSerialNumber()
        self.device_info = {
            "model": chosen.GetModelName(),
            "serial": chosen.GetSerialNumber(),
            "device_class": chosen.GetDeviceClass(),
        }

        freq = get_value(cam, "TimestampTickFrequency") or get_value(cam, "GevTimestampTickFrequency")
        if freq:
            self.timestamp_frequency = float(freq)
        elif chosen.GetDeviceClass() == "BaslerUsb":
            self.timestamp_frequency = 1e9      # USB3 Vision timestamps are in ns
        else:
            self.timestamp_frequency = None

        log.info(f"Connected: {chosen.GetModelName()} | serial {self.serial} | "
                 f"pypylon {getattr(pylon, '__version__', 'unknown')}")

    def _stop_grabbing_locked(self):
        self.stop_event.set()
        cam = self.camera
        try:
            if cam is not None and cam.IsGrabbing():
                cam.StopGrabbing()
        except Exception:
            pass
        t = self.acq_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=5.0)
            if t.is_alive():
                log.error("Acquisition thread did not stop within 5 s.")
        self.acq_thread = None

    def _teardown_camera(self):
        cam = self.camera
        if cam is None:
            return
        self._stop_grabbing_locked()
        for fn in (cam.Close,
                   lambda: cam.RegisterConfiguration(None, pylon.RegistrationMode_ReplaceAll,
                                                     pylon.Cleanup_None),
                   cam.DestroyDevice):
            try:
                fn()
            except Exception:
                pass
        self.camera = None
        self.removal_handler = None

    def close(self):
        self.shutdown_event.set()
        if self.is_recording():
            self.stop_recording("application closing")
        self.want_acquisition = False
        with self.cam_lock:
            self._teardown_camera()
        try:
            self.frame_grab_queue.put_nowait(None)
        except Exception:
            pass

    # ---------------- configuration ----------------------------------------

    def _require_camera(self):
        if self.camera is None:
            raise RuntimeError("Camera is not connected.")

    def _require_idle(self):
        self._require_camera()
        if self.camera.IsGrabbing():
            raise RuntimeError("Stop acquisition first.")

    def _refresh_geometry(self):
        cam = self.camera
        self.width = int(get_value(cam, "Width", self.width))
        self.height = int(get_value(cam, "Height", self.height))
        self.pixel_format = str(get_value(cam, "PixelFormat", "Mono8"))

    def _apply_settings(self):
        cam = self.camera
        st = self.settings
        ok, msg = set_value(cam, "PixelFormat", "Mono8")
        if str(get_value(cam, "PixelFormat", "")) != "Mono8":
            raise RuntimeError(f"Could not set PixelFormat=Mono8 ({msg})")
        for name, val in (("AcquisitionMode", "Continuous"), ("ExposureAuto", "Off"),
                          ("GainAuto", "Off"), ("BalanceWhiteAuto", "Off"),
                          ("TriggerSelector", "FrameStart"), ("TriggerMode", "Off")):
            if node(cam, name) is not None:
                set_value(cam, name, val)
        self._neutral_processing()
        ok, msg = self._apply_binning(*st["binning"], st.get("binning_mode", DEFAULT_BINNING_MODE))
        if not ok:
            log.warning(f"Binning not applied as requested: {msg}")
        if st["roi"] is None:
            self._apply_full_roi()
        else:
            st["roi"] = self._apply_roi(*st["roi"])
        self._apply_exposure(st["exposure_us"])
        self._apply_gain(st["gain_db"])
        self._apply_fps(st["fps"])
        self._enable_chunks()
        self._refresh_geometry()
        self._verify_fixed_settings()
        log.info(
            f"Configured: {self.width}x{self.height} {self.pixel_format} | "
            f"exposure {get_value(cam, 'ExposureTime', '?')} us | gain {get_value(cam, 'Gain', '?')} dB | "
            f"{get_value(cam, 'AcquisitionFrameRate', 0):.3f} fps set, "
            f"{get_value(cam, 'ResultingFrameRate', 0):.3f} fps resulting"
        )

    def _verify_fixed_settings(self):
        """Read the camera back: every automatic adjustment must be OFF and
        exposure/gain must be what was asked for. Refuse to run otherwise -
        a recording with silently changing brightness is worse than none."""
        cam = self.camera
        st = self.settings
        bad = []
        for name in ("ExposureAuto", "GainAuto", "BalanceWhiteAuto"):
            if node(cam, name) is not None and str(get_value(cam, name, "?")) != "Off":
                bad.append(f"{name} = {get_value(cam, name, '?')}")
        if get_value(cam, "LUTEnable") is True:
            bad.append("LUTEnable = True")
        g = get_value(cam, "Gamma")
        if g is not None and abs(float(g) - 1.0) > 1e-3:
            bad.append(f"Gamma = {g}")
        for name in ("BslContrast", "BslBrightness"):
            v = get_value(cam, name)
            if v is not None and abs(float(v)) > 1e-6:
                bad.append(f"{name} = {v}")
        if str(get_value(cam, "TriggerMode", "Off")) != "Off":
            bad.append("TriggerMode = On")
        if bad:
            raise RuntimeError(
                "The camera did not accept fixed settings (" + "; ".join(bad) + "). Close pylon Viewer "
                "and any other camera program, unplug/replug the camera, and start again."
            )
        exp = get_value(cam, "ExposureTime")
        gain = get_value(cam, "Gain")
        if exp is not None and abs(float(exp) - st["exposure_us"]) > max(1.0, 0.002 * st["exposure_us"]):
            log.warning(f"Exposure is {float(exp):.1f} us, not the requested {st['exposure_us']:.1f} us "
                        "(outside the camera's range?).")
            st["exposure_us"] = float(exp)
        if gain is not None and abs(float(gain) - st["gain_db"]) > 0.05:
            log.warning(f"Gain is {float(gain):.2f} dB, not the requested {st['gain_db']:.2f} dB.")
            st["gain_db"] = float(gain)
        log.info("Camera brightness is FIXED: auto exposure OFF, auto gain OFF, LUT off, gamma 1.0, "
                 f"contrast neutral | exposure {exp} us, gain {gain} dB")

    def _enable_chunks(self):
        cam = self.camera
        if not node_writable(cam, "ChunkModeActive"):
            log.warning("Chunk mode unavailable: per-frame camera metadata limited to BlockID/TimeStamp.")
            return
        try:
            cam.ChunkModeActive.Value = True
        except Exception as exc:
            log.warning(f"ChunkModeActive: {exc}")
            return
        avail = enum_values(cam, "ChunkSelector")
        enabled = []
        for sel in ("Timestamp", "FrameID", "ExposureTime", "Gain", "PayloadCRC16", "CRCChecksum"):
            if sel not in avail:
                continue
            try:
                cam.ChunkSelector.Value = sel
                cam.ChunkEnable.Value = True
                enabled.append(sel)
            except Exception as exc:
                log.warning(f"Chunk {sel}: {exc}")
        log.info("Chunks enabled: " + (", ".join(enabled) or "none"))

    def _apply_exposure(self, us):
        return set_value(self.camera, "ExposureTime", float(us))

    def _apply_gain(self, db):
        return set_value(self.camera, "Gain", float(db))

    def _apply_fps(self, fps):
        set_value(self.camera, "AcquisitionFrameRateEnable", True)
        ok, msg = set_value(self.camera, "AcquisitionFrameRate", float(fps))
        res = get_value(self.camera, "ResultingFrameRate")
        try:
            self._resulting_fps = float(res) if res is not None else None
            if res is not None and float(res) < float(fps) - 0.01:
                log.warning(f"Resulting frame rate {float(res):.3f} fps < requested {float(fps):.3f} "
                            "(exposure too long or ROI too large?).")
        except Exception:
            pass
        return ok, msg

    def _neutral_processing(self):
        """Pixels must be the sensor's values: switch off every in-camera
        look-up / contrast / gamma / shift stage (e.g. a LUT left enabled by
        pylon Viewer would silently remap all pixel values)."""
        cam = self.camera
        changed = []
        for name, neutral in (("LUTEnable", False), ("Gamma", 1.0), ("BslBrightness", 0.0),
                              ("BslContrast", 0.0), ("BslContrastMode", "Linear"),
                              ("DigitalShift", 0)):
            if node(cam, name) is None:
                continue
            before = get_value(cam, name)
            if before == neutral:
                continue
            ok, msg = set_value(cam, name, neutral)
            changed.append(f"{name}: {before} -> {neutral}" + ("" if ok else f" (FAILED: {msg})"))
        if changed:
            log.info("Camera image processing set to neutral (raw sensor values): " + "; ".join(changed))

    def _apply_binning(self, h, v, mode=DEFAULT_BINNING_MODE):
        """Binning in the camera FPGA (Region1). The in-sensor stage is reset to
        1x1 so settings left behind by pylon Viewer cannot stack on top."""
        cam = self.camera
        sels = enum_values(cam, "BinningSelector")
        if node_writable(cam, "BinningSelector"):
            for sel in ("Sensor", "Region1"):
                if sel in sels:
                    set_value(cam, "BinningSelector", sel)
                    set_value(cam, "BinningHorizontal", 1)
                    set_value(cam, "BinningVertical", 1)
            if "Region1" in sels:
                set_value(cam, "BinningSelector", "Region1")
        okh, mh = set_value(cam, "BinningHorizontal", int(h))
        okv, mv = set_value(cam, "BinningVertical", int(v))
        msgs = [mh, mv]
        if int(h) > 1 or int(v) > 1:
            for n in ("BinningHorizontalMode", "BinningVerticalMode"):
                if mode in enum_values(cam, n):
                    msgs.append(set_value(cam, n, mode)[1])
        got = (int(get_value(cam, "BinningHorizontal", 0)), int(get_value(cam, "BinningVertical", 0)))
        if got != (int(h), int(v)):
            return False, f"camera kept binning {got[0]}x{got[1]} (asked {h}x{v})"
        return okh and okv, "; ".join(msgs)

    def _apply_full_roi(self):
        cam = self.camera
        set_value(cam, "OffsetX", 0)
        set_value(cam, "OffsetY", 0)
        for name in ("Width", "Height"):
            nd = node(cam, name)
            if nd is None:
                continue
            try:
                if nd.IsWritable():
                    nd.Value = nd.Max
            except Exception:
                pass
        self._refresh_geometry()

    def _apply_roi(self, x, y, w, h):
        """Offsets to 0 first (Width/Height limits depend on them), then size,
        then offsets clamped against the limits for the NEW size."""
        cam = self.camera
        set_value(cam, "OffsetX", 0)
        set_value(cam, "OffsetY", 0)
        lw, lh = node_limits(cam, "Width"), node_limits(cam, "Height")
        if lw:
            w = clamp_inc(w, *lw)
        if lh:
            h = clamp_inc(h, *lh)
        set_value(cam, "Width", int(w))
        set_value(cam, "Height", int(h))
        lx, ly = node_limits(cam, "OffsetX"), node_limits(cam, "OffsetY")
        if lx:
            x = clamp_inc(x, *lx)
        if ly:
            y = clamp_inc(y, *ly)
        set_value(cam, "OffsetX", int(x))
        set_value(cam, "OffsetY", int(y))
        self._refresh_geometry()
        return (int(get_value(cam, "OffsetX", x)), int(get_value(cam, "OffsetY", y)),
                self.width, self.height)

    def apply_exposure(self, us):
        with self.cam_lock:
            self._require_camera()
            self._expect_new_params()
            ok, msg = self._apply_exposure(us)
            if ok:
                self.settings["exposure_us"] = float(get_value(self.camera, "ExposureTime", us))
                self._apply_fps(self.settings["fps"])    # re-check resulting fps
        log.log(logging.INFO if ok else logging.WARNING, msg)
        return ok

    def apply_gain(self, db):
        with self.cam_lock:
            self._require_camera()
            self._expect_new_params()
            ok, msg = self._apply_gain(db)
            if ok:
                self.settings["gain_db"] = float(get_value(self.camera, "Gain", db))
        log.log(logging.INFO if ok else logging.WARNING, msg)
        return ok

    def apply_fps(self, fps):
        with self.cam_lock:
            self._require_camera()
            self._expect_new_params()
            ok, msg = self._apply_fps(fps)
            if ok:
                self.settings["fps"] = float(fps)
        log.log(logging.INFO if ok else logging.WARNING, msg)
        return ok

    def _expect_new_params(self):
        """The user changed a setting: the next frames legitimately carry new
        exposure/gain values, so re-learn the reference instead of alarming."""
        self._ref_params = None
        self._ref_grace_until = time.monotonic() + 1.0

    def _check_fixed_params(self, exposure, gain):
        """Exposure and gain are stamped into every frame BY THE CAMERA. If they
        change while nobody changed a setting, something is adjusting the
        camera automatically: count it, log it, show it in red."""
        if exposure is None and gain is None:
            return
        with self.stats_lock:
            self.stats.last_exposure_us = exposure
            self.stats.last_gain_db = gain
        if self._ref_params is None or time.monotonic() < self._ref_grace_until:
            self._ref_params = (exposure, gain)
            return
        ref_e, ref_g = self._ref_params
        changed = []
        if exposure is not None and ref_e is not None and abs(exposure - ref_e) > max(1.0, 0.002 * ref_e):
            changed.append(f"exposure {ref_e:.0f} -> {exposure:.0f} us")
        if gain is not None and ref_g is not None and abs(gain - ref_g) > 0.05:
            changed.append(f"gain {ref_g:.2f} -> {gain:.2f} dB")
        if changed:
            with self.stats_lock:
                self.stats.param_changes += 1
            RL.log("param_change", logging.ERROR,
                   "CAMERA CHANGED ITS OWN SETTINGS: " + ", ".join(changed)
                   + " - automatic adjustment is supposed to be OFF!", 2)
            self._record_event("camera_setting_changed", "; ".join(changed))
            self._ref_params = (exposure, gain)

    def set_binning(self, b: int, mode: str = DEFAULT_BINNING_MODE):
        """Changes the recorded resolution (inside the camera). The ROI is
        reset to the full field of view because its units change."""
        with self.cam_lock:
            self._require_idle()
            ok, msg = self._apply_binning(b, b, mode)
            if not ok:
                self._apply_binning(*self.settings["binning"], self.settings["binning_mode"])
                if self.settings["roi"] is None:
                    self._apply_full_roi()
                else:
                    self._apply_roi(*self.settings["roi"])
                raise RuntimeError(f"Camera refused {b}x{b} binning: {msg}")
            self.settings["binning"] = (int(b), int(b))
            self.settings["binning_mode"] = mode
            self.settings["roi"] = None
            self._apply_full_roi()
            self._apply_fps(self.settings["fps"])
        log.info(f"Resolution: {b}x{b} binning ({mode}) in camera -> {self.width}x{self.height}; ROI reset to full view")
        return ok

    def set_full_sensor_roi(self):
        with self.cam_lock:
            self._require_idle()
            self._apply_full_roi()
            self.settings["roi"] = None
            self._apply_fps(self.settings["fps"])
        log.info(f"ROI set to full sensor: {self.width}x{self.height}")

    def set_roi(self, x, y, w, h):
        with self.cam_lock:
            self._require_idle()
            roi = self._apply_roi(x, y, w, h)
            self.settings["roi"] = roi
            self._apply_fps(self.settings["fps"])
        log.info(f"Camera ROI applied: x={roi[0]} y={roi[1]} {roi[2]}x{roi[3]}")
        return roi

    def log_capabilities(self):
        cam = self.camera
        for n in ("DeviceFirmwareVersion", "SensorWidth", "SensorHeight", "WidthMax", "HeightMax",
                  "BinningHorizontalMode", "BinningVerticalMode", "DeviceLinkSpeed",
                  "DeviceLinkThroughputLimitMode", "DeviceLinkThroughputLimit",
                  "BslUSBSpeedMode", "DeviceTemperature"):
            if node(cam, n) is not None:
                log.info(f"CAP {n}: {get_value(cam, n, '<unreadable>')}")

    def camera_info(self) -> dict:
        cam = self.camera
        fields = [
            "DeviceModelName", "DeviceSerialNumber", "DeviceFirmwareVersion",
            "Width", "Height", "OffsetX", "OffsetY", "PixelFormat",
            "BinningHorizontal", "BinningVertical", "BinningHorizontalMode",
            "BinningVerticalMode", "BinningSelector",
            "ExposureTime", "Gain", "ExposureAuto", "GainAuto", "Gamma", "BlackLevel",
            "AcquisitionFrameRate", "AcquisitionFrameRateEnable", "ResultingFrameRate",
            "DeviceLinkThroughputLimit", "DeviceLinkThroughputLimitMode",
            "BslUSBSpeedMode", "DeviceTemperature",
        ]
        out = {}
        for f in fields:
            v = get_value(cam, f, None)
            if v is not None:
                out[f] = v if isinstance(v, (int, float, str, bool)) else safe_json(v)
        out["device"] = self.device_info
        out["timestamp_tick_frequency_hz"] = self.timestamp_frequency
        return out

    # ---------------- acquisition ------------------------------------------

    def start_acquisition(self, timeout_s=5.0):
        if self.reconnecting:
            raise RuntimeError("Camera is reconnecting; wait.")
        with self.cam_lock:
            if not self.is_connected():
                self._teardown_camera()
                self._open_camera(self.serial)
                self._apply_settings()
            if self.is_acquiring():
                return
            self.want_acquisition = True
            self._start_grabbing_locked(reset_stats=True)
        if not self.first_frame.wait(timeout_s):
            reason = self.acq_error or f"no valid frame within {timeout_s:.0f} s"
            self.stop_acquisition()
            raise RuntimeError(f"Acquisition startup failed: {reason}")
        log.info("Acquisition started; first valid frame received.")

    def _start_grabbing_locked(self, reset_stats: bool):
        cam = self.camera
        self._refresh_geometry()
        if self.pixel_format != "Mono8":
            raise RuntimeError(f"PixelFormat is {self.pixel_format}; only Mono8 is supported.")
        self.stop_event.clear()
        self.first_frame.clear()
        self.acq_error = ""
        self.last_block_id = None
        self.last_frame_id = None
        self.last_ts = None
        self.failed_since_good = 0
        self.last_frame_mono_ns = None
        self._pylon_last = {}
        self._expect_new_params()
        if reset_stats:
            with self.stats_lock:
                self.stats = AcqStats()
            self.received_index = 0
        # Driver buffers sized in bytes: small frames (binning) get more of them.
        nbuf = int(np.clip(PYLON_BUFFER_BYTES // max(1, self.width * self.height),
                           PYLON_BUFFER_MIN, PYLON_BUFFER_MAX))
        try:
            cam.MaxNumBuffer.Value = nbuf
        except Exception as exc:
            log.warning(f"MaxNumBuffer could not be set: {exc}")
        self.pylon_buffers = nbuf
        # Baselines of the camera's own error counters (cumulative since power-up).
        self._cam_counter_base = {k: get_value(cam, n) for k, n in self._CAM_COUNTERS}
        self._cam_counter_t = time.monotonic()
        cam.StartGrabbing(pylon.GrabStrategy_OneByOne)
        self.acq_thread = threading.Thread(
            target=self._acquisition_loop, args=(cam,), name="BaslerAcquisition", daemon=True
        )
        self.acq_thread.start()

    def stop_acquisition(self):
        self.want_acquisition = False
        with self.cam_lock:
            self._stop_grabbing_locked()

    def _acquisition_loop(self, cam):
        win_set_thread_priority(THREAD_PRIORITY_HIGHEST)
        fps_t0 = time.perf_counter()
        fps_n = 0
        stat_t = time.monotonic()
        stall_ns = int(max(NO_FRAME_STALL_S, 5.0 / max(float(self.settings["fps"]), 0.1)) * 1e9)
        start_ns = host_ns()
        consecutive_errors = 0
        reason = None
        try:
            while not self.stop_event.is_set():
                if self.device_removed.is_set():
                    reason = "camera device removed (USB disconnect)"
                    break
                try:
                    res = cam.RetrieveResult(RETRIEVE_TIMEOUT_MS, pylon.TimeoutHandling_ThrowException)
                except pylon.TimeoutException:
                    with self.stats_lock:
                        self.stats.timeouts += 1
                    if host_ns() - (self.last_frame_mono_ns or start_ns) > stall_ns:
                        reason = f"no frame for > {stall_ns / 1e9:.1f} s (camera stall)"
                        break
                    continue
                except Exception as exc:
                    if self.stop_event.is_set():
                        break
                    if self.device_removed.is_set() or self._safe(cam.IsCameraDeviceRemoved, False):
                        reason = "camera device removed (USB disconnect)"
                        break
                    if not self._safe(cam.IsGrabbing, False):
                        reason = f"camera stopped grabbing: {exc}"
                        break
                    with self.stats_lock:
                        self.stats.acquisition_errors += 1
                    RL.log("acq_exc", logging.WARNING, f"Acquisition exception: {exc}", 5)
                    if host_ns() - (self.last_frame_mono_ns or start_ns) > stall_ns:
                        reason = f"no frame for > {stall_ns / 1e9:.1f} s after errors: {exc}"
                        break
                    time.sleep(0.005)
                    continue

                if not self._safe(res.IsValid, True):
                    # StopGrabbing hands back an empty result; it is not a frame.
                    self._safe(res.Release, None)
                    continue
                try:
                    if self._process_result(res):
                        fps_n += 1
                    consecutive_errors = 0
                except Exception as exc:
                    if self.stop_event.is_set():
                        break
                    consecutive_errors += 1
                    with self.stats_lock:
                        self.stats.acquisition_errors += 1
                    RL.log("proc_exc", logging.ERROR, f"Frame processing error: {exc}", 5)
                    if consecutive_errors >= 30:
                        reason = f"30 consecutive frame-processing errors: {exc}"
                        break
                finally:
                    try:
                        res.Release()
                    except Exception:
                        pass

                now = time.perf_counter()
                if now - fps_t0 >= 1.0:
                    with self.stats_lock:
                        self.stats.actual_fps = fps_n / (now - fps_t0)
                    fps_n = 0
                    fps_t0 = now
                if time.monotonic() - stat_t >= 1.0:
                    stat_t = time.monotonic()
                    self._poll_pylon_stats(cam)
        except Exception:
            reason = "acquisition thread crashed:\n" + traceback.format_exc()

        if reason and not self.stop_event.is_set():
            self._acquisition_lost(reason)

    @staticmethod
    def _safe(fn, default):
        try:
            return fn()
        except Exception:
            return default

    def _process_result(self, res) -> bool:
        if not res.GrabSucceeded():
            bid = self._safe(lambda: int(res.BlockID), None)
            if bid is not None and (self.last_block_id is None or bid > self.last_block_id):
                self.last_block_id = bid
            self.failed_since_good += 1         # its FrameID is used up: don't count it twice
            desc = f"{self._safe(lambda: res.ErrorCode, '?')} {self._safe(lambda: res.ErrorDescription, '')}"
            with self.stats_lock:
                self.stats.grab_failures += 1
            RL.log("grab_fail", logging.ERROR, f"GRAB FAILURE (frame lost): {desc}", 2)
            self._record_event("grab_failed", desc)
            return False

        system_ns = time.time_ns()
        mono_ns = host_ns()
        block_id = self._safe(lambda: int(res.BlockID), None)
        frame_id = self._chunk_int(res, "ChunkFrameID")
        ts = self._chunk_int(res, "ChunkTimestamp")
        if ts is None:
            ts = self._safe(lambda: int(res.TimeStamp), None)
        ts_s = ts / self.timestamp_frequency if (ts is not None and self.timestamp_frequency) else None
        exposure = self._chunk_float(res, "ChunkExposureTime")
        gain = self._chunk_float(res, "ChunkGain")
        self._check_fixed_params(exposure, gain)
        crc_ok = None
        try:
            if res.HasCRC():
                crc_ok = bool(res.CheckCRC())
        except Exception:
            pass
        if crc_ok is False:
            with self.stats_lock:
                self.stats.crc_errors += 1
            RL.log("crc", logging.ERROR, f"CRC ERROR on BlockID {block_id} (frame kept, flagged in CSV)", 2)
            self._record_event("crc_error", f"block_id={block_id}")

        self._check_continuity(block_id, frame_id, ts)
        self.last_frame_mono_ns = mono_ns
        idx = self.received_index
        self.received_index += 1

        w = int(res.Width)
        h = int(res.Height)
        ox = self._safe(lambda: int(res.OffsetX), 0)
        oy = self._safe(lambda: int(res.OffsetY), 0)

        def packet(slot, array):
            return FramePacket(
                slot=slot, array=array, received_index=idx, block_id=block_id,
                frame_id=frame_id, camera_timestamp_ticks=ts, camera_timestamp_s=ts_s,
                system_time_ns=system_ns, monotonic_ns=mono_ns, exposure_us=exposure,
                gain_db=gain, crc_ok=crc_ok, width=w, height=h, offset_x=ox, offset_y=oy,
                pixel_format="Mono8",
            )

        # Zero-copy view of the pylon buffer. pypylon raises if the view is
        # still referenced after the block, so every copy happens inside it.
        with res.GetArrayZeroCopy() as arr:
            if arr.dtype != np.uint8 or arr.ndim != 2 or arr.shape != (h, w):
                raise RuntimeError(f"unexpected frame buffer {arr.dtype} {arr.shape}; only Mono8 is supported")
            if self.preview_wanted.is_set() or self.grab_pending:
                p = packet(None, arr.copy())
                with self.preview_lock:
                    if self.preview_wanted.is_set():
                        self.preview = p
                        self.preview_wanted.clear()
                    if self.grab_pending > 0:
                        self.grab_pending -= 1
                        try:
                            self.frame_grab_queue.put_nowait(p)
                        except queue.Full:
                            log.warning("Frame-grab queue full; grab skipped.")
            if self.recording_active:
                self._record_frame(arr, packet, mono_ns)
            del arr

        with self.stats_lock:
            self.stats.acquired += 1
            self.stats.last_block_id = block_id
        self.first_frame.set()
        return True

    def _check_continuity(self, block_id, frame_id, ts):
        """Count frames missing between two received frames.

        FrameID is assigned by the camera when a frame is ACQUIRED, BlockID
        when it is SENT. Measured on this camera: when the PC falls behind, the
        camera drops frames internally -> FrameID jumps but BlockID does not.
        So FrameID counts every loss and BlockID tells where it happened.
        Without FrameID, the camera timestamp is used instead."""
        block_gap = 0
        if block_id is not None and self.last_block_id is not None:
            block_gap = max(0, block_id - self.last_block_id - 1)
        period = 1.0 / max(self.effective_fps(), 0.1)
        dt = None
        if ts is not None and self.last_ts is not None and self.timestamp_frequency:
            dt = (ts - self.last_ts) / self.timestamp_frequency

        if frame_id is not None and self.last_frame_id is not None:
            d = frame_id - self.last_frame_id - 1
            if d < 0:
                RL.log("fid_back", logging.WARNING,
                       f"Camera FrameID went backwards {self.last_frame_id} -> {frame_id} (counter reset)", 5)
            missing = max(0, d - self.failed_since_good)
        elif dt is not None:
            missing = max(0, int(round(dt / period)) - 1 - self.failed_since_good)
        else:
            missing = max(0, block_gap - self.failed_since_good)

        if missing > 0:
            inside = block_gap == 0
            with self.stats_lock:
                self.stats.gaps += missing
                if inside:
                    self.stats.camera_drops += missing
                else:
                    self.stats.transport_drops += missing
            where = ("dropped INSIDE the camera (the PC did not read frames fast enough)" if inside
                     else "lost between camera and PC (USB link / driver)")
            RL.log("gap", logging.ERROR,
                   f"FRAMES LOST: {missing} {where}. FrameID {self.last_frame_id}->{frame_id}, "
                   f"BlockID {self.last_block_id}->{block_id}", 1)
            self._record_event(
                "frame_gap",
                f"{'camera' if inside else 'transport'}: FrameID {self.last_frame_id}->{frame_id} "
                f"BlockID {self.last_block_id}->{block_id}",
                missing,
            )
        elif dt is not None and dt > 2.5 * period:
            RL.log("ts_gap", logging.WARNING,
                   f"No frame for {dt * 1e3:.0f} ms although no frame is missing "
                   "(camera paused acquisition?)", 10)

        if block_id is not None:
            self.last_block_id = block_id
        if frame_id is not None:
            self.last_frame_id = frame_id
        if ts is not None:
            self.last_ts = ts
        self.failed_since_good = 0

    def _record_frame(self, arr, packet, mono_ns):
        s = self.session
        if s is None or not s.accepting:
            return
        bufs = s.pool.buffers     # stays valid even if the pool is released meanwhile
        if not bufs:
            return
        if arr.shape != s.shape:
            RL.log("geom", logging.CRITICAL, "Frame size changed during recording; stopping recording.", 5)
            self.stop_recording("frame size changed during recording")
            return
        slot = s.pool.acquire(None)
        if slot is None:
            # Disk is behind. Keep holding this frame; pylon's buffers take the
            # next ones. Anything the camera then drops shows up as a BlockID gap.
            RL.log("pool_full", logging.WARNING,
                   "RAM buffer FULL: disk writer is behind. Holding frames in pylon buffers; "
                   "any camera-side drop will be counted.", 5)
            t0 = time.monotonic()
            while slot is None:
                if self.stop_event.is_set() or not s.accepting:
                    return
                slot = s.pool.acquire(0.05)
            waited = time.monotonic() - t0
            with self.stats_lock:
                self.stats.pool_waits += 1
                self.stats.pool_wait_max_s = max(self.stats.pool_wait_max_s, waited)
            if waited > 0.2:
                self._record_event("ram_buffer_full_wait", f"{waited:.2f}s")
        np.copyto(bufs[slot], arr)
        pkt = packet(slot, bufs[slot])
        with self.record_lock:
            ok = self.session is s and s.accepting
            if ok:
                s.q.put(pkt)
        if not ok:
            s.pool.release(slot)
            return
        if s.max_ns and mono_ns - s.start_mono_ns >= s.max_ns:
            self.stop_recording("maximum recording duration reached")

    def _record_event(self, kind, detail="", count=1):
        s = self.session
        if s is None or not s.accepting:
            return
        with self.record_lock:
            if self.session is s and s.accepting:
                s.q.put(EventItem(kind, detail, count))

    def _poll_pylon_stats(self, cam):
        try:
            sg = cam.GetStreamGrabberNodeMap()
        except Exception:
            return
        for key, name in (("missed", "Statistic_Missed_Frame_Count"),
                          ("failed", "Statistic_Failed_Buffer_Count")):
            try:
                v = int(sg.GetNode(name).GetValue())
            except Exception:
                continue
            last = self._pylon_last.get(key, 0)
            if v > last:
                d = v - last
                with self.stats_lock:
                    if key == "missed":
                        self.stats.pylon_missed += d
                    else:
                        self.stats.pylon_failed_buffers += d
                log.error(f"pylon stream statistics: {name} +{d} (total {v} this grab session)")
                self._record_event(f"pylon_{key}", name, d)
            self._pylon_last[key] = v

        # The camera's own counters (a USB register read each; every few seconds).
        if time.monotonic() - self._cam_counter_t < CAMERA_COUNTER_POLL_S:
            return
        self._cam_counter_t = time.monotonic()
        for key, name in self._CAM_COUNTERS:
            v = get_value(cam, name)
            base = self._cam_counter_base.get(key)
            if v is None or base is None:
                continue
            total = int(v) - int(base)
            field_name = {"dropped": "cam_reported_drops", "usb_link": "usb_link_errors",
                          "usb_phy": "usb_phy_errors"}[key]
            with self.stats_lock:
                prev = getattr(self.stats, field_name)
                if total > prev:
                    setattr(self.stats, field_name, total)
            if total > prev:
                if key == "dropped":
                    RL.log("cam_drop", logging.ERROR,
                           f"Camera reports {total} dropped frame(s) this session "
                           "(cross-check of the FrameID gap count).", 5)
                else:
                    RL.log("usb_err", logging.WARNING,
                           f"Camera USB {key.split('_')[1]} errors this session: {total}. If this keeps "
                           "rising, use another USB3 port / cable (no hub).", 60)
                    self._record_event(f"{key}_errors", name, total - prev)

    @staticmethod
    def _chunk_int(result, attr):
        try:
            return int(getattr(result, attr).Value)
        except Exception:
            return None

    @staticmethod
    def _chunk_float(result, attr):
        try:
            return float(getattr(result, attr).Value)
        except Exception:
            return None

    # ---------------- disconnect / reconnect --------------------------------

    def _acquisition_lost(self, reason):
        self.acq_error = reason
        with self.stats_lock:
            self.stats.disconnects += 1
        log.error(f"ACQUISITION LOST: {reason}")
        with self.record_lock:
            s = self.session
            if s is not None and s.accepting:
                s.q.put(SegmentBreak(reason))
        self._post("acq_lost", reason=reason)
        if self.auto_reconnect and self.want_acquisition and not self.shutdown_event.is_set():
            t = self.reconnect_thread
            if t is None or not t.is_alive():
                self.reconnect_thread = threading.Thread(
                    target=self._reconnect_loop, name="CameraReconnect", daemon=True
                )
                self.reconnect_thread.start()

    def _reconnect_loop(self):
        self.reconnecting = True
        attempt = 0
        t0 = time.monotonic()
        try:
            while self.want_acquisition and not self.shutdown_event.is_set():
                attempt += 1
                try:
                    with self.cam_lock:
                        if not self.want_acquisition:
                            break
                        self._teardown_camera()
                        self._open_camera(self.serial)
                        self._apply_settings()
                        s = self.session
                        if s is not None and s.accepting and (self.height, self.width) != s.shape:
                            log.critical("Frame size after reconnect differs from the recording; "
                                         "stopping the recording (data so far is kept).")
                            self.stop_recording("frame size changed after reconnect")
                        self._start_grabbing_locked(reset_stats=False)
                    if not self.first_frame.wait(5.0):
                        raise RuntimeError("no frame within 5 s after reconnect")
                    outage = time.monotonic() - t0
                    with self.stats_lock:
                        self.stats.reconnects += 1
                    log.warning(f"CAMERA RECONNECTED after {outage:.1f} s ({attempt} attempt(s)); "
                                "recording continues in a new chunk.")
                    self._record_event("reconnected", f"outage {outage:.1f}s, {attempt} attempt(s)")
                    self._post("reconnected")
                    return
                except Exception as exc:
                    RL.log("reconnect", logging.WARNING, f"Reconnect attempt {attempt} failed: {exc}", 10)
                    if self.shutdown_event.wait(RECONNECT_INTERVAL_S):
                        break
        finally:
            self.reconnecting = False

    # ---------------- recording ---------------------------------------------

    def start_recording(self, directory: Path, name: str, max_duration_s: float,
                        chunk_minutes: float, pool_bytes: int, codec: str = DEFAULT_CODEC,
                        encoder_choice: str = DEFAULT_ENCODER_CHOICE, gpu: dict | None = None) -> Path:
        if not self.is_acquiring():
            raise RuntimeError("Start acquisition first.")
        if self.reconnecting:
            raise RuntimeError("Camera is reconnecting.")
        if self.writer_busy():
            raise RuntimeError("The previous recording is still writing its last frames; try again in a moment.")
        if self.encoder is None:
            raise RuntimeError("Recording needs ffmpeg.exe (not found).")
        if codec not in CODECS:
            raise RuntimeError(f"Unknown video codec {codec!r}.")
        if not (MIN_CHUNK_MINUTES <= chunk_minutes <= MAX_CHUNK_MINUTES):
            raise RuntimeError(f"Chunk length must be {MIN_CHUNK_MINUTES:g}-{MAX_CHUNK_MINUTES:g} minutes.")

        with self.cam_lock:
            w, h = self.width, self.height
            fps = self.effective_fps()
            cam_info = self.camera_info()
            settings = dict(self.settings)
        fb = w * h

        n = max(POOL_MIN_FRAMES, int(pool_bytes // fb))
        avail = available_ram_bytes()
        if avail is not None and n * fb + RAM_HEADROOM_BYTES > avail:
            n2 = int((avail - RAM_HEADROOM_BYTES) // fb)
            if n2 < POOL_MIN_FRAMES:
                raise RuntimeError(
                    f"Not enough free RAM for the recording buffer: {mib(avail):,.0f} MiB free, "
                    f"need >= {mib(POOL_MIN_FRAMES * fb + RAM_HEADROOM_BYTES):,.0f} MiB. Close other programs."
                )
            log.warning(f"RAM buffer reduced to {n2} frames ({mib(n2 * fb):,.0f} MiB): low free RAM.")
            n = n2
        try:
            pool = FramePool(n, h, w)
        except MemoryError:
            raise RuntimeError(f"Could not allocate the {mib(n * fb):,.0f} MiB RAM buffer. "
                               "Lower 'RAM buffer MiB' or close other programs.")
        locked = win_lock_memory(pool.buffers)
        if locked:
            log.info(f"RAM buffer locked in physical memory ({mib(locked):,.0f} MiB): "
                     "Windows cannot swap it out, even when RAM runs low.")
        else:
            log.info("RAM buffer could not be locked in physical memory (not critical).")

        # Encoder settings are fixed for the whole recording, so its chunks can
        # be joined by stream copy at the end. A GPU encoder is only offered
        # here if it passed the availability check in this program run.
        encoder, preset, crf, why = choose_encoder(codec, encoder_choice, w, h, fps, saved_speed_table(), gpu)

        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        root = unique_dir(directory, f"{sanitize_name(name)}_{stamp}")
        session = RecordingSession(root, w, h, fps, chunk_minutes, max_duration_s, pool, cam_info, settings,
                                   codec=codec, preset=preset, crf=crf, encoder=encoder)
        session.staging.mkdir(parents=True, exist_ok=True)
        (session.staging / ACTIVE_MARKER).write_text(f"pid={os.getpid()}\n", encoding="utf-8")

        fh = logging.FileHandler(root / "recording.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter(LOG_FORMAT, LOG_DATEFMT))
        log.addHandler(fh)
        session.log_handler = fh

        atomic_write_json(root / "session.json", {
            "application": APP_NAME,
            "started_utc": utc_iso_ns(session.start_system_ns),
            "camera": cam_info,
            "settings": settings,
            "recording": {
                "width": w, "height": h, "fps": fps, "frame_bytes": fb,
                "raw_rate_MBps": fb * fps / 1e6,
                "chunk_minutes": chunk_minutes,
                "frames_per_chunk": session.frames_per_chunk,
                "max_duration_s": max_duration_s,
                "ram_pool_frames": n,
                "pylon_buffers": self.pylon_buffers,
                "fsync_interval_s": FSYNC_INTERVAL_S,
                "codec": codec, "encoder": encoder, "gpu": is_gpu_encoder(encoder),
                "encoder_choice": encoder_choice, "encoder_reason": why,
                "preset": preset, "crf": crf,
                "lossless": CODECS[codec]["lossless"],
                "encoder_args": encoder_args(codec, preset, crf, w, h, encoder),
                "container": VIDEO_CONTAINER,
                "joined_container": CODECS[codec]["joined_ext"].lstrip("."),
                JOIN_MARK: True,
            },
            "software": {
                "python": sys.version,
                "pypylon": getattr(pylon, "__version__", "unknown") if pylon else None,
                "numpy": np.__version__,
                "opencv": cv2.__version__,
                "ffmpeg": self.encoder.version_line,
            },
        })

        writer = RawChunkWriter(session, self.encoder, self._post, self.stop_recording)
        session.writer = writer
        writer.start()
        with self.record_lock:
            # Max duration counts from the moment frames are accepted.
            session.start_mono_ns = host_ns()
            self.session = session
            self.recording_active = True

        log.info(f"RECORDING STARTED: {root}")
        log.info(
            f"{w}x{h} Mono8 @ {fps:.3f} fps = {fb * fps / 1e6:.1f} MB/s RAW | chunks of "
            f"{session.frames_per_chunk:,} frames ({chunk_minutes:g} min) | RAM buffer {n} frames "
            f"({mib(n * fb):,.0f} MiB, {n / fps:.1f} s) | fsync every {FSYNC_INTERVAL_S:g} s"
        )
        if CODECS[codec]["lossless"]:
            log.info("Video: FFV1, bit-exact lossless (large files).")
        else:
            log.info(f"Video: {encoder_label(codec, encoder, preset, crf)}, visually lossless ({why}); "
                     f"joined into one {CODECS[codec]['joined_ext']} at the end.")
        return root

    def stop_recording(self, reason="user") -> bool:
        """Non-blocking. The writer drains everything queued before _END."""
        with self.record_lock:
            s = self.session
            if s is None or not s.accepting:
                return False
            s.accepting = False
            self.recording_active = False
            s.stop_reason = reason
            s.q.put(EventItem("recording_stop", reason))
            s.q.put(_END)
        log.info(f"RECORDING STOP ({reason}); RAW writer draining {s.pool.used()} buffered frame(s).")
        self._post("recording_stopping", reason=reason)
        return True

    def check_max_duration(self):
        """Backup for the frame-exact check, e.g. while the camera is lost."""
        s = self.session
        if s is not None and s.accepting and s.max_ns:
            if host_ns() - s.start_mono_ns >= s.max_ns:
                self.stop_recording("maximum recording duration reached")

    # ---------------- preview / frame grab ----------------------------------

    def request_preview(self):
        self.preview_wanted.set()

    def take_preview(self) -> FramePacket | None:
        with self.preview_lock:
            return self.preview

    def request_frame_grab(self):
        if not self.is_acquiring():
            log.info("Frame grab: acquisition is not running.")
            return
        with self.preview_lock:
            if self.grab_pending >= 8:
                log.warning("Frame-grab requests pending; request refused.")
                return
            self.grab_pending += 1
        with self.stats_lock:
            self.stats.frame_grab_requests += 1

    def _frame_grab_worker(self):
        while True:
            p = self.frame_grab_queue.get()
            if p is None:
                return
            try:
                s = self.session
                root = (s.root / "frame_grabs") if (s is not None and s.accepting) else self.default_grab_dir
                root.mkdir(parents=True, exist_ok=True)
                fid = str(p.block_id) if p.block_id is not None else f"recv{p.received_index}"
                path = root / f"frame_{fid}_{p.system_time_ns}.tif"
                if Image is not None:
                    Image.fromarray(p.array).save(path, compression="tiff_lzw")
                else:
                    cv2.imwrite(str(path), p.array)
                with self.stats_lock:
                    self.stats.frame_grab_completed += 1
                log.info(f"Frame grab saved: {path}")
            except Exception as exc:
                log.error(f"Frame-grab error: {exc}")


# ---------------------------------------------------------------------------
# Pre-recording checks
# ---------------------------------------------------------------------------

SETTINGS_FILENAME = "recorder_settings.json"


def settings_path() -> Path:
    """Next to the program (portable folder) if writable, else %APPDATA%."""
    here = Path(__file__).resolve().parent
    probe = here / ".write_test"
    try:
        probe.write_text("x")
        probe.unlink()
        return here / SETTINGS_FILENAME
    except OSError:
        d = Path(os.environ.get("APPDATA", str(Path.home()))) / "BaslerIRRecorder"
        d.mkdir(parents=True, exist_ok=True)
        return d / SETTINGS_FILENAME


def load_user_settings() -> dict:
    return read_json(settings_path()) or {}


def save_user_settings(data: dict):
    try:
        atomic_write_json(settings_path(), data)
    except Exception as exc:
        log.warning(f"Could not save settings: {exc}")


def default_output_dir() -> Path:
    drives = fixed_drives()
    if drives:
        return Path(drives[0][0]) / "Basler_Recordings"     # local disk with most free space
    return Path.home() / "Basler_Recordings"


_INSTANCE_MUTEX = None


def win_single_instance() -> bool:
    """False if another copy of the recorder is already running."""
    global _INSTANCE_MUTEX
    if not IS_WINDOWS:
        return True
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        _INSTANCE_MUTEX = k32.CreateMutexW(None, False, "Local\\BaslerIRRecorder_single_instance")
        return ctypes.get_last_error() != 183          # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def auto_pool_bytes() -> int:
    avail = available_ram_bytes()
    if avail is None:
        return 512 * 1024 * 1024
    return int(min(POOL_AUTO_MAX_BYTES, avail * POOL_AUTO_FREE_RAM_FRACTION))


def speed_key(encoder: str, preset: str) -> str:
    """Key of an encoder setting in the measured speed table."""
    return f"gpu:{encoder}" if is_gpu_encoder(encoder) else (preset or "-")


def encoder_fps_estimate(codec: str, preset: str, width: int, height: int, speed: dict | None) -> float | None:
    """Encode + check frames/s of this PC for these settings, scaled from
    the CHECK this PC measurement; None if never measured."""
    if not speed or not speed.get("pixels"):
        return None
    v = (speed.get(codec) or {}).get(preset or "-")
    return None if not v else v * speed["pixels"] / max(1, width * height)


def backlog_bytes(raw_rate_bps: float, fps: float, enc_fps: float | None, max_s: float) -> float:
    """RAW waiting on disk at the end of the recording when the encoder is
    slower than the camera. Frames are never lost for this: the disk is the
    buffer. It only has to fit."""
    if not enc_fps or enc_fps >= fps:
        return 0.0
    return raw_rate_bps * max_s * (1.0 - enc_fps / fps)


def preflight(out_dir: Path, raw_rate_bps: float, chunk_s: float, max_s: float, ratio: float,
              codec_name: str = CODECS[DEFAULT_CODEC]["name"], fps: float = DEFAULT_FPS,
              enc_fps: float | None = None):
    """Returns (errors, warnings). Errors block recording; warnings ask."""
    errors, warns = [], []
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        return [f"Cannot create output folder {out_dir}: {exc}"], []

    fs = (volume_filesystem(out_dir) or "").upper()
    if fs in ("FAT", "FAT32"):
        errors.append(f"{out_dir} is on a {fs} volume (4 GB file limit). Use an NTFS drive.")
    elif fs == "EXFAT":
        warns.append("Output drive is exFAT (no journaling): a crash or power cut can corrupt files. NTFS is safer.")

    probe = out_dir / f".write_probe_{os.getpid()}"
    try:
        with open(probe, "wb") as f:
            f.write(b"probe")
            f.flush()
            os.fsync(f.fileno())
        probe.unlink()
    except Exception as exc:
        errors.append(f"Cannot write to {out_dir}: {exc}")
        return errors, warns

    free = shutil.disk_usage(out_dir).free
    chunk_bytes = raw_rate_bps * chunk_s
    reserve = DISK_RESERVE_BYTES + (OS_DRIVE_RESERVE_BYTES if is_system_drive(out_dir) else 0)
    need_min = 2 * chunk_bytes + reserve
    if free < need_min:
        errors.append(
            f"Not enough free space: {gb(free):.1f} GB free, need at least {gb(need_min):.1f} GB "
            f"(2 RAW chunks of {gb(chunk_bytes):.1f} GB + {gb(reserve):.0f} GB reserve). "
            "Shrink the ROI, choose a lower Resolution (Quarter), or free space."
        )
    else:
        backlog = backlog_bytes(raw_rate_bps, fps, enc_fps, max_s)
        est_total = raw_rate_bps * max_s * ratio + 2 * chunk_bytes + reserve
        if backlog:
            behind_h = backlog / max(raw_rate_bps * (enc_fps / fps), 1) / 3600
            msg = (f"This PC converts {codec_name} at ~{enc_fps:.0f} frames/s, the camera makes "
                   f"{fps:.0f}/s. No frame is lost for this (every frame is saved RAW first), but RAW "
                   f"piles up on disk: ~{gb(backlog):.0f} GB extra by the end of {fmt_hms(max_s)}, "
                   f"finished ~{behind_h:.1f} h after the recording (leave the program open).")
            if free < est_total + backlog:
                errors.append(msg + f" Only {gb(free):.0f} GB is free, so the disk would fill and THEN "
                                    "frames would be lost. Choose H.264 (faster), a smaller ROI or Quarter "
                                    "resolution, a shorter max duration, or free space.")
            else:
                warns.append(msg + f" {gb(free):.0f} GB is free, enough for that.")
        elif enc_fps is None and "FFV1" not in codec_name:
            warns.append("This PC's encoder speed was never measured. Run 'CHECK this PC.bat' once, so the "
                         "program can pick the right setting and warn if the PC is too slow.")
        if free < est_total:
            mins = max(0.0, (free - 2 * chunk_bytes - reserve) / max(raw_rate_bps * ratio, 1) / 60)
            warns.append(
                f"Free space {gb(free):.1f} GB is probably NOT enough for {fmt_hms(max_s)} at "
                f"{raw_rate_bps / 1e6:.1f} MB/s RAW (~{ratio:.1%} after {codec_name}): estimated limit "
                f"~{mins:.0f} min, and only if the encoder keeps up. Shrink the ROI, choose a lower "
                "Resolution (Quarter), or free space."
            )
    if windows_restart_pending():
        warns.append(
            "Windows has an update waiting to RESTART this PC and may do it by itself during a long "
            "recording. Restart the PC first, or pause updates (Settings > Windows Update > Pause)."
        )
    if raw_rate_bps > HDD_RATE_WARN_BPS:
        warns.append(
            f"RAW data rate {raw_rate_bps / 1e6:.0f} MB/s is high for a hard disk while encoding "
            "at the same time. The encoder will pause whenever the RAW writer needs the disk, so "
            "the RAW backlog (and disk use) can grow. A smaller ROI or Quarter resolution is safer."
        )
    return errors, warns


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

_VIEW_LUTS = {f: np.clip(np.arange(256) * f, 0, 255).astype(np.uint8) for f in VIEW_CHOICES.values()}


def compose_live_view(full: np.ndarray, small: np.ndarray, factor: int, show_clipped: bool) -> np.ndarray:
    """Display image for the live view: a FIXED gain (x1 = the real recorded
    values) - never re-stretched per frame, so moving the camera cannot make
    the picture brighter or darker. Pixels whose RECORDED value is 255 are
    painted red (found at full resolution so single pixels are not lost)."""
    view = cv2.LUT(small, _VIEW_LUTS[factor]) if factor != 1 else small
    if show_clipped:
        clipped = full == 255
        if clipped.any():
            if clipped.shape != small.shape:
                clipped = cv2.resize(clipped.view(np.uint8) * 255, (small.shape[1], small.shape[0]),
                                     interpolation=cv2.INTER_AREA) > 0
            view = cv2.cvtColor(view, cv2.COLOR_GRAY2RGB)
            view[clipped] = (255, 0, 0)
    return view

LOUPE_SRC_PX = 40          # camera pixels around the cursor shown in the ROI magnifier
LOUPE_SCALE = 5


class LiveView:
    """One place that shows the live picture: the pane in the main window or
    the pop-out window. Each has its own canvas and screen <-> camera-pixel
    transform. The ROI selection itself lives in the App in CAMERA pixels,
    so the same rectangle shows in whichever view is used, follows resizing
    and can be fine-tuned with the number fields."""

    def __init__(self, app: "App", parent):
        self.app = app
        self.canvas = tk.Canvas(parent, bg="black", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.img_id = None
        self.tk_image = None
        self.loupe_img = None
        self.disp = None
        self.mouse = None
        c = self.canvas
        c.bind("<ButtonPress-1>", lambda e: app.roi_mouse_down(self, e))
        c.bind("<B1-Motion>", lambda e: app.roi_mouse_move(self, e))
        c.bind("<ButtonRelease-1>", lambda e: app.roi_mouse_up(self, e))
        c.bind("<Motion>", self._on_motion)
        c.bind("<Leave>", self._on_leave)
        c.bind("<Configure>", lambda e: app.rerender_soon())

    # ---- picture -----------------------------------------------------------

    def render(self, p: FramePacket, factor: int, show_clipped: bool):
        """Fit the frame to the canvas (also ENLARGED, with crisp pixels, so a
        small or cropped frame fills a big window and an ROI can be placed
        exactly). Only the screen copy is scaled; the recording never is."""
        img = p.array
        h, w = img.shape
        c = self.canvas
        cw, ch = max(c.winfo_width(), 50), max(c.winfo_height(), 50)
        scale = min(cw / w, ch / h)
        dw, dh = max(1, int(w * scale)), max(1, int(h * scale))
        if scale < 1.0:
            small = cv2.resize(img, (dw, dh), interpolation=cv2.INTER_AREA)
        elif scale > 1.0:
            small = cv2.resize(img, (dw, dh), interpolation=cv2.INTER_NEAREST)
        else:
            small = img
        view = compose_live_view(img, small, factor, show_clipped)
        self.tk_image = ImageTk.PhotoImage(Image.fromarray(view))
        ox, oy = (cw - dw) // 2, (ch - dh) // 2
        if self.img_id is None:
            c.delete("placeholder")
            self.img_id = c.create_image(ox, oy, image=self.tk_image, anchor="nw", tags="image")
            c.tag_lower("image")
        else:
            c.itemconfigure(self.img_id, image=self.tk_image)
            c.coords(self.img_id, ox, oy)
        self.disp = {"ox": ox, "oy": oy, "sx": dw / w, "sy": dh / h, "iw": w, "ih": h,
                     "cam_ox": p.offset_x, "cam_oy": p.offset_y}
        self.draw_overlay()

    def show_placeholder(self, text: str):
        c = self.canvas
        c.delete("all")
        self.img_id = None
        self.disp = None
        c.create_text(max(c.winfo_width(), 200) // 2, max(c.winfo_height(), 100) // 2, text=text,
                      fill="#bbbbbb", font=("Segoe UI", 12), justify="center", tags="placeholder")

    # ---- coordinates -------------------------------------------------------

    def cam_from_canvas(self, x: float, y: float) -> tuple[int, int] | None:
        d = self.disp
        if not d:
            return None
        ix = min(max((x - d["ox"]) / d["sx"], 0), d["iw"])
        iy = min(max((y - d["oy"]) / d["sy"], 0), d["ih"])
        return int(round(d["cam_ox"] + ix)), int(round(d["cam_oy"] + iy))

    def canvas_from_cam(self, cx: float, cy: float) -> tuple[float, float]:
        d = self.disp
        return d["ox"] + (cx - d["cam_ox"]) * d["sx"], d["oy"] + (cy - d["cam_oy"]) * d["sy"]

    def inside_image(self, x: float, y: float) -> bool:
        d = self.disp
        return bool(d) and d["ox"] <= x < d["ox"] + d["iw"] * d["sx"] and d["oy"] <= y < d["oy"] + d["ih"] * d["sy"]

    # ---- overlay: ROI rectangle, size label, magnifier ----------------------

    def draw_overlay(self):
        c = self.canvas
        c.delete("roi")
        a = self.app
        if not self.disp:
            return
        sel = a.roi_sel
        if sel:
            x, y, w, h = sel
            x1, y1 = self.canvas_from_cam(x, y)
            x2, y2 = self.canvas_from_cam(x + w, y + h)
            c.create_rectangle(x1, y1, x2, y2, outline="#ff3030", width=2, tags="roi")
            c.create_rectangle(x1, y1, x2, y2, outline="#ffffff", width=1, dash=(4, 4), tags="roi")
            ty = y1 - 4 if y1 > 18 else y2 + 16
            c.create_text(x1 + 4, ty, anchor="sw", text=f"x={x} y={y}   {w} x {h} px", fill="#ffff66",
                          font=("Consolas", 11, "bold"), tags="roi")
        if a.roi_draw_enabled:
            c.create_text(10, 10, anchor="nw", fill="#ffff66", font=("Segoe UI", 11, "bold"), tags="roi",
                          text="DRAW ROI: drag a rectangle on the picture (the magnifier helps with the corners).")
            if self.mouse and self.inside_image(*self.mouse):
                self._draw_loupe()

    def _draw_loupe(self):
        p = self.app._last_preview
        d = self.disp
        if p is None or not d or ImageTk is None:
            return
        cam = self.cam_from_canvas(*self.mouse)
        img = p.array
        ih, iw = img.shape
        n = min(LOUPE_SRC_PX, iw, ih)
        ix, iy = cam[0] - d["cam_ox"], cam[1] - d["cam_oy"]
        x0 = int(min(max(ix - n // 2, 0), iw - n))
        y0 = int(min(max(iy - n // 2, 0), ih - n))
        crop = img[y0:y0 + n, x0:x0 + n]
        factor = VIEW_CHOICES.get(self.app.view_var.get(), 1)
        if factor != 1:
            crop = cv2.LUT(crop, _VIEW_LUTS[factor])
        big = cv2.resize(crop, (n * LOUPE_SCALE, n * LOUPE_SCALE), interpolation=cv2.INTER_NEAREST)
        self.loupe_img = ImageTk.PhotoImage(Image.fromarray(big))
        c = self.canvas
        size = n * LOUPE_SCALE
        cw = c.winfo_width()
        lx = 10 if self.mouse[0] > cw / 2 else cw - size - 10       # away from the cursor
        ly = 34
        c.create_image(lx, ly, image=self.loupe_img, anchor="nw", tags="roi")
        cx = lx + (ix - x0 + 0.5) * LOUPE_SCALE
        cy = ly + (iy - y0 + 0.5) * LOUPE_SCALE
        c.create_rectangle(lx, ly, lx + size, ly + size, outline="#ffff66", width=2, tags="roi")
        c.create_line(cx, ly, cx, ly + size, fill="#ff3030", tags="roi")
        c.create_line(lx, cy, lx + size, cy, fill="#ff3030", tags="roi")
        c.create_text(lx + 4, ly + size + 4, anchor="nw", fill="#ffff66", font=("Consolas", 10),
                      text=f"x={cam[0]} y={cam[1]}  (x{LOUPE_SCALE})", tags="roi")

    def _on_motion(self, e):
        self.mouse = (e.x, e.y)
        self.app.update_cursor_info(self, e.x, e.y)
        if self.app.roi_draw_enabled and not self.app.roi_drag:
            self.draw_overlay()

    def _on_leave(self, _e):
        self.mouse = None
        self.app.cursor_var.set("")
        if self.app.roi_draw_enabled:
            self.draw_overlay()


class App:
    def __init__(self, root, log_path: Path):
        self.root = root
        self.root.title(APP_NAME)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.root.geometry(f"{min(1500, sw - 40)}x{min(980, sh - 90)}+10+10")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.report_callback_exception = self._tk_exception
        self.log_path = log_path

        self.events = queue.Queue()
        self.worker = CameraWorker(self.events)
        self.tools = detect_ffmpeg_tools()
        self._mixed_q = queue.Queue()        # GPU-failed questions from the encoder thread
        self._mixed_dialog = None
        self.encoder = (ChunkEncoder(self.tools, pause_fn=self.worker.encoder_should_pause,
                                     post_event=self.worker._post, ask_mixed=self._ask_mixed)
                        if self.tools["ffmpeg"] else None)
        self.worker.encoder = self.encoder

        # Everything the user set last time (folder, camera settings, ROI ...).
        us = load_user_settings()
        st = self.worker.settings
        for key, cast in (("exposure_us", float), ("gain_db", float), ("fps", float)):
            if key in us:
                try:
                    st[key] = cast(us[key])
                except (TypeError, ValueError):
                    pass
        if us.get("binning") in BINNING_CHOICES:
            st["binning"] = (us["binning"], us["binning"])
        if us.get("binning_mode") in ("Average", "Sum"):
            st["binning_mode"] = us["binning_mode"]
        if isinstance(us.get("roi"), list) and len(us["roi"]) == 4:
            st["roi"] = tuple(int(v) for v in us["roi"])
        # Expected frame size until the camera reports the real one.
        if st["roi"]:
            self.worker.width, self.worker.height = st["roi"][2], st["roi"][3]
        else:
            self.worker.width = SENSOR_WIDTH // st["binning"][0]
            self.worker.height = SENSOR_HEIGHT // st["binning"][0]
        chunk = us.get("chunk_minutes", DEFAULT_CHUNK_MINUTES)
        try:
            chunk = max(MIN_CHUNK_MINUTES, float(chunk))
        except (TypeError, ValueError):
            chunk = DEFAULT_CHUNK_MINUTES

        self.output_dir = tk.StringVar(value=us.get("output_dir") or str(default_output_dir()))
        self.record_name = tk.StringVar(value=us.get("record_name", "experiment"))
        self.exposure_var = tk.StringVar(value=f"{st['exposure_us']:g}")
        self.gain_var = tk.StringVar(value=f"{st['gain_db']:g}")
        self.fps_var = tk.StringVar(value=f"{st['fps']:g}")
        self.duration_var = tk.StringVar(value=us.get("max_duration", DEFAULT_MAX_DURATION))
        self.chunk_var = tk.StringVar(value=f"{chunk:g}")
        self.pool_var = tk.StringVar(value=us.get("ram_buffer", "auto"))
        self.res_var = tk.StringVar(value=RES_LABELS[st["binning"][0]])
        codec = us.get("codec") if us.get("codec") in CODECS else DEFAULT_CODEC
        self.codec_var = tk.StringVar(value=CODECS[codec]["label"])
        self.codec_var.trace_add("write", lambda *_: self._save_settings())
        ech = us.get("encoder_choice") if us.get("encoder_choice") in ENCODER_CHOICES else DEFAULT_ENCODER_CHOICE
        self.encoder_var = tk.StringVar(value=ENCODER_CHOICES[ech])
        self.encoder_var.trace_add("write", lambda *_: self._save_settings())
        # GPU availability check, in the background so the window opens at once.
        self.gpu = None                  # result of probe_gpu_encoders, None until done
        self.gpu_done = threading.Event()
        self.gpu_var = tk.StringVar(value="GPU: checking ...")
        self._gpu_text = "GPU: checking ..."      # written by the check thread
        if self.tools["ffmpeg"]:
            threading.Thread(target=self._gpu_check, name="GPUCheck", daemon=True).start()
        else:
            self.gpu_done.set()
        self.binmode_var = tk.StringVar(value=st["binning_mode"])
        self.roi_var = tk.StringVar(value="ROI: full view" if st["roi"] is None
                                    else "ROI: x={}, y={}, {}x{}".format(*st["roi"]))
        self.size_var = tk.StringVar(value="")
        self.view_var = tk.StringVar(value=us.get("view") if us.get("view") in VIEW_CHOICES
                                     else next(iter(VIEW_CHOICES)))
        self.clip_var = tk.BooleanVar(value=bool(us.get("show_clipped", True)))
        self.view_var.trace_add("write", lambda *_: self._save_settings())
        self.clip_var.trace_add("write", lambda *_: self._save_settings())
        self.cam_var = tk.StringVar(value="Camera exposure / gain: --")
        self._user_stopped_live = False
        self._camera_missing = False

        self.status_var = tk.StringVar(value="DISCONNECTED")
        self.banner_var = tk.StringVar(value="")
        self.acq_var = tk.StringVar(value="Acquisition: OFF")
        self.rec_var = tk.StringVar(value="Recording: OFF")
        self.frames_var = tk.StringVar(value="Acquired: 0 | Recorded: 0")
        self.loss_var = tk.StringVar(value="Lost frames: 0")
        self.pool_status_var = tk.StringVar(value="RAM buffer: --")
        self.writer_var = tk.StringVar(value="Writer: --")
        self.video_var = tk.StringVar(value="Videos verified 0")
        self.enc_var = tk.StringVar(value="Encoder: idle")
        self.disk_var = tk.StringVar(value="Disk: --")
        self.reconnect_var = tk.StringVar(value="Camera lost: 0 | reconnects: 0")

        # ROI being drawn / edited, in CAMERA pixels (x, y, w, h); shared by all views
        self.roi_sel = None
        self.roi_drag = None                 # (view, start camera point) while dragging
        self.roi_draw_enabled = False
        self.roi_fields = {k: tk.StringVar(value="") for k in ("x", "y", "w", "h")}
        self.cursor_var = tk.StringVar(value="")
        self.pop_status_var = tk.StringVar(value="")
        self.popout = None                   # pop-out live-view window (Toplevel) or None
        self._popout_geometry = us.get("popout_geometry")
        self.pop_view = None
        self.dock_view = None
        self._popout_fullscreen = False
        self._rerender_pending = False

        self._last_preview = None
        self.live_stats = None
        self._disk_free = None
        self._disk_t = 0.0
        self._keep_awake = (False, False)
        self._closing = False
        self._destroyed = False

        self._power = power_info()
        self._power_t = time.monotonic()
        self._build_ui()
        self.shutdown_blocker = windows_shutdown_blocker(self.root, lambda: self.worker.is_recording(),
                                                         self._on_power_event)
        self._log_startup()
        self.after_status()
        self.after_display()
        self.root.after(500, self._auto_connect)
        self.root.after(1500, self._startup_recovery_scan)
        if us.get("popout_open"):
            self.root.after(700, lambda: self.open_popout(self._popout_geometry))

    # ---------------- infrastructure ----------------------------------------

    def _tk_exception(self, exc, val, tb):
        log.error("GUI callback error", exc_info=(exc, val, tb))

    def _gpu_check(self):
        try:
            r = probe_gpu_encoders(self.tools["ffmpeg"])
            ok = [f"{CODECS[c]['name']}: {r[c]['vendor']} {r[c]['encoder']}" for c in ("H265", "H264") if r.get(c)]
            for note in r.get("_notes", []):
                log.info(f"GPU check: {note}")
            if ok:
                log.info("GPU check: working GPU encoder(s): " + "; ".join(ok))
                self._gpu_text = ("GPU ready: " + "; ".join(ok))
            else:
                log.info("GPU check: no working GPU encoder on this PC; the CPU encodes.")
                self._gpu_text = ("GPU: none works on this PC (CPU encodes)")
            self.gpu = r
        except Exception as exc:
            log.warning(f"GPU check failed: {exc}")
            self.gpu = {"_notes": [str(exc)]}
            self._gpu_text = ("GPU: check failed (CPU encodes)")
        finally:
            self.gpu_done.set()

    def _encoder_choice(self) -> str:
        return ENCODER_CHOICE_BY_LABEL.get(self.encoder_var.get(), DEFAULT_ENCODER_CHOICE)

    # ---------------- GPU failed: ask before mixing -------------------------

    def _ask_mixed(self, job, exc):
        """Called in the ENCODER thread. Shows the question in the window and
        waits for the answer. While a recording is running, no answer within
        MIXED_ASK_TIMEOUT_S means 'use the CPU': otherwise RAW would pile up
        on disk until it is full, and only that could cost frames."""
        live = self.worker.is_recording()
        req = {"job": job, "exc": str(exc), "event": threading.Event(), "answer": None, "live": live,
               "deadline": (time.monotonic() + MIXED_ASK_TIMEOUT_S) if live else None}
        self._mixed_q.put(req)
        log.warning(f"GPU encoding failed for {job.final_dir.name}/{job.stem}; waiting for your answer in "
                    "the question window (frames keep being saved).")
        while not req["event"].wait(0.5):
            if self.encoder is not None and self.encoder.shutdown_event.is_set():
                return "keep", "program closed before an answer"
            if req["deadline"] and time.monotonic() > req["deadline"]:
                req["timed_out"] = True
                return "cpu", (f"no answer within {MIXED_ASK_TIMEOUT_S // 60} min while recording "
                               "(automatic, so the disk does not fill)")
        return req["answer"], "user"

    def _drain_mixed(self):
        if self._mixed_dialog is not None:
            d, req = self._mixed_dialog
            if req.get("timed_out") or req["event"].is_set():
                try:
                    d.destroy()
                except Exception:
                    pass
                self._mixed_dialog = None
                if req.get("timed_out"):
                    messagebox.showwarning(APP_NAME, "No answer in time: the rest of this recording is encoded "
                                                     "on the CPU. The merged video will be tagged MIXED-ENCODERS. "
                                                     "Nothing was lost.")
            elif req["deadline"]:
                left = max(0, int(req["deadline"] - time.monotonic()))
                d.countdown.set(f"If nobody answers within {left // 60}:{left % 60:02d}, the CPU is used "
                                "(so the disk cannot fill).")
            return
        try:
            req = self._mixed_q.get_nowait()
        except queue.Empty:
            return
        job = req["job"]
        d = tk.Toplevel(self.root)
        d.title("GPU encoding failed - your decision")
        d.attributes("-topmost", True)
        d.transient(self.root)
        d.protocol("WM_DELETE_WINDOW", lambda: None)      # must answer with a button
        raw_gb = job.raw_path.stat().st_size / 1e9 if job.raw_path.exists() else 0.0
        text = (
            f"The graphics chip (GPU encoder {job.encoder}) could not encode\n"
            f"{job.final_dir.name} / {job.stem}, also after a second try.\n"
            f"Error: {req['exc'][:300]}\n\n"
            "NOTHING IS LOST: the frames are safe on disk (RAW). Recording continues.\n\n"
            "What should happen with the rest of this recording?"
        )
        ttk.Label(d, text=text, justify="left", padding=12, wraplength=620).pack(fill="x")
        d.countdown = tk.StringVar(value="")
        ttk.Label(d, textvariable=d.countdown, foreground="#b00020", padding=(12, 0)).pack(fill="x")

        def answer(a):
            req["answer"] = a
            req["event"].set()
            log.info(f"Your answer for {job.final_dir.name}/{job.stem}: {a}")
            try:
                d.destroy()
            except Exception:
                pass
            self._mixed_dialog = None

        bf = ttk.Frame(d, padding=12)
        bf.pack(fill="x")
        ttk.Button(bf, text="Use the CPU for the rest of this recording\n(one merged video, tagged MIXED-ENCODERS; "
                            "the CSV says which frames came from which encoder)",
                   command=lambda: answer("cpu")).pack(fill="x", pady=3)
        ttk.Button(bf, text="Try the GPU again\n(e.g. after closing other programs)",
                   command=lambda: answer("gpu")).pack(fill="x", pady=3)
        ttk.Button(bf, text=f"Keep the RAW and decide later\n(no video for this part yet; needs "
                            f"~{raw_gb:.1f} GB per part on disk until finished)",
                   command=lambda: answer("keep")).pack(fill="x", pady=3)
        self._mixed_dialog = (d, req)
        d.lift()

    def _log_startup(self):
        t = self.tools
        log.info(f"{APP_NAME} | Python {sys.version.split()[0]} | log file: {self.log_path}")
        if t["ffmpeg"]:
            log.info(f"FFmpeg: {t['ffmpeg']} | {t['ffmpeg_version']}")
            log.info(f"Encoder: {self.encoder.threads} threads, below-normal priority, "
                     f"{' '.join(self.encoder.fps_mode_args)}")
        else:
            log.warning("ffmpeg.exe not found (PATH or <env>\\Library\\bin). Recording is disabled.")
        avail = available_ram_bytes()
        if avail is not None:
            log.info(f"Free RAM: {mib(avail):,.0f} MiB | auto RAM buffer: {mib(auto_pool_bytes()):,.0f} MiB")
        log.info(f"Video: {CODECS[self._codec()]['name']} | RAW chunk -> MKV -> every frame verified -> RAW deleted -> "
                 "chunks joined into one file when the recording is complete.")
        pw = self._power
        log.info("Power: " + ", ".join([
            "on battery" if pw.get("on_battery") else "on mains power",
            "Modern Standby PC (screen kept on while recording)" if pw.get("modern_standby") else "classic sleep (S3)",
            (f"lid closes -> {_LID_ACTIONS.get(pw.get('lid_action_ac'), '?')} (on charger)" if pw.get("lid_present")
             else "no lid"),
            "shutdown/restart held while recording" if self.shutdown_blocker else "shutdown protection unavailable",
        ]))
        for wtxt in power_warnings(pw):
            log.warning("POWER: " + wtxt)
        if not saved_speed_table():
            log.warning("This PC's encoder speed was never measured: run 'CHECK this PC.bat' once, so the "
                        f"best encoder setting is used (until then: preset '{DEFAULT_PRESET}').")

    def _build_ui(self):
        top = ttk.Frame(self.root, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text=APP_NAME, font=("Segoe UI", 18, "bold")).pack(side="left")
        ttk.Label(top, text="  a2A2048-114umBAS - Mono8 - every frame kept and verified").pack(
            side="left", padx=15)

        self._top_frame = top
        self.banner = tk.Label(self.root, textvariable=self.banner_var, font=("Segoe UI", 12, "bold"),
                               fg="white", bg=self.root.cget("bg"), anchor="w", padx=10)
        self._banner_shown = False            # packed only while there is a message

        controls = ttk.LabelFrame(self.root, text="Acquisition / recording", padding=8)
        controls.pack(fill="x", padx=8, pady=4)
        style = ttk.Style(self.root)
        style.configure("Big.TButton", font=("Segoe UI", 11, "bold"), padding=(10, 6))
        ttk.Button(controls, text="START RECORDING", style="Big.TButton",
                   command=self.start_recording).grid(row=0, column=0, padx=3)
        ttk.Button(controls, text="STOP RECORDING", style="Big.TButton",
                   command=self.stop_recording).grid(row=0, column=1, padx=(3, 25))
        for col, (text, cmd) in enumerate((
            ("Start live view", self.start_acquisition),
            ("Stop live view", self.stop_acquisition),
            ("Save snapshot (TIFF)", self.frame_grab),
            ("Finish unfinished videos...", self.recover_dialog),
        ), start=2):
            ttk.Button(controls, text=text, command=cmd).grid(row=0, column=col, padx=3)

        params = ttk.LabelFrame(self.root, text="Camera parameters", padding=8)
        params.pack(fill="x", padx=8, pady=4)
        ttk.Label(params, text="Exposure us").grid(row=0, column=0)
        ttk.Entry(params, textvariable=self.exposure_var, width=10).grid(row=0, column=1)
        ttk.Button(params, text="Apply", command=self.apply_exposure).grid(row=0, column=2)
        ttk.Label(params, text="Gain dB").grid(row=0, column=3, padx=(15, 2))
        ttk.Entry(params, textvariable=self.gain_var, width=10).grid(row=0, column=4)
        ttk.Button(params, text="Apply", command=self.apply_gain).grid(row=0, column=5)
        ttk.Label(params, text="FPS").grid(row=0, column=6, padx=(15, 2))
        ttk.Entry(params, textvariable=self.fps_var, width=8).grid(row=0, column=7)
        ttk.Button(params, text="Apply", command=self.apply_fps).grid(row=0, column=8)
        ttk.Label(params, text="Resolution").grid(row=0, column=9, padx=(15, 2))
        ttk.Combobox(params, textvariable=self.res_var, values=[RES_LABELS[b] for b in BINNING_CHOICES],
                     state="readonly", width=24).grid(row=0, column=10)
        ttk.Combobox(params, textvariable=self.binmode_var, values=("Average", "Sum"),
                     state="readonly", width=8).grid(row=0, column=11, padx=2)
        ttk.Button(params, text="Apply", command=self.apply_binning).grid(row=0, column=12)
        ttk.Label(params, text="(in camera)").grid(row=0, column=13, padx=(6, 2))

        roi_frame = ttk.LabelFrame(self.root, text="Camera ROI", padding=8)
        roi_frame.pack(fill="x", padx=8, pady=4)
        self._roi_toolbar(roi_frame).pack(fill="x")

        out = ttk.LabelFrame(self.root, text="Recording", padding=8)
        out.pack(fill="x", padx=8, pady=4)
        ttk.Label(out, text="Folder").grid(row=0, column=0)
        ttk.Entry(out, textvariable=self.output_dir, width=60).grid(row=0, column=1)
        ttk.Button(out, text="Browse", command=self.choose_output_dir).grid(row=0, column=2)
        ttk.Label(out, text="Name").grid(row=0, column=3, padx=(15, 2))
        ttk.Entry(out, textvariable=self.record_name, width=16).grid(row=0, column=4)
        ttk.Label(out, text="Max HH:MM:SS").grid(row=0, column=5, padx=(15, 2))
        ttk.Entry(out, textvariable=self.duration_var, width=10).grid(row=0, column=6)
        ttk.Label(out, text=f"Chunk min (>= {MIN_CHUNK_MINUTES:g})").grid(row=0, column=7, padx=(15, 2))
        ttk.Entry(out, textvariable=self.chunk_var, width=6).grid(row=0, column=8)
        ttk.Label(out, text="RAM buffer MB").grid(row=0, column=9, padx=(15, 2))
        ttk.Entry(out, textvariable=self.pool_var, width=7).grid(row=0, column=10)
        ttk.Label(out, text="Video").grid(row=1, column=0, pady=(4, 0))
        vrow = ttk.Frame(out)
        vrow.grid(row=1, column=1, columnspan=10, sticky="w", pady=(4, 0))
        self.codec_box = ttk.Combobox(vrow, textvariable=self.codec_var, state="readonly", width=42,
                                      values=[CODECS[c]["label"] for c in ("H265", "H264", "FFV1")])
        self.codec_box.pack(side="left")
        ttk.Label(vrow, text="Encoder").pack(side="left", padx=(15, 2))
        self.encoder_box = ttk.Combobox(vrow, textvariable=self.encoder_var, state="readonly", width=32,
                                        values=list(ENCODER_CHOICES.values()))
        self.encoder_box.pack(side="left")
        ttk.Label(vrow, textvariable=self.gpu_var, foreground="#555555").pack(side="left", padx=(10, 0))
        ttk.Label(out, textvariable=self.size_var, foreground="#1a4f8b").grid(
            row=2, column=0, columnspan=11, sticky="w", pady=(4, 0))

        # Live view (left, gets all the height left over) | status + log (right).
        # The divider can be dragged; POP OUT gives the picture its own window.
        main = ttk.Panedwindow(self.root, orient=tk.HORIZONTAL)
        main.pack(fill="both", expand=True, padx=8, pady=5)
        view_frame = ttk.LabelFrame(main, text="Live view", padding=4)
        main.add(view_frame, weight=5)
        vbar = ttk.Frame(view_frame)
        vbar.pack(fill="x", pady=(0, 3))
        ttk.Button(vbar, text="POP OUT (big window)", command=self.toggle_popout).pack(side="left", padx=(0, 10))
        self._view_controls(vbar).pack(side="left")
        ttk.Label(view_frame, textvariable=self.cursor_var, font=("Consolas", 9),
                  foreground="#555555").pack(side="bottom", anchor="w")
        self.dock_view = LiveView(self, view_frame)

        right = ttk.Frame(main)
        main.add(right, weight=2)
        status = ttk.LabelFrame(right, text="Status", padding=6)
        status.pack(fill="x")
        self.status_label = ttk.Label(status, textvariable=self.status_var, font=("Segoe UI", 12, "bold"))
        self.status_label.pack(anchor="w", pady=2)
        for var in (
            self.acq_var, self.cam_var, self.rec_var, self.frames_var, self.loss_var,
            self.pool_status_var, self.writer_var, self.video_var, self.enc_var,
            self.disk_var, self.reconnect_var,
        ):
            lbl = ttk.Label(status, textvariable=var, font=("Consolas", 9), wraplength=560, justify="left")
            lbl.pack(anchor="w", pady=1)
            if var is self.cam_var:
                self.cam_label = lbl
        log_frame = ttk.LabelFrame(right, text="Log", padding=4)
        log_frame.pack(fill="both", expand=True, pady=(4, 0))
        self.log_text = tk.Text(log_frame, height=6, width=60, wrap="none")
        sb = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        sb.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)
        self.log_text.configure(yscrollcommand=sb.set)

    def _drain_log(self):
        lines = []
        for _ in range(500):
            try:
                lines.append(_GUI_LOG_QUEUE.get_nowait())
            except queue.Empty:
                break
        if not lines:
            return
        self.log_text.insert("end", "\n".join(lines) + "\n")
        n = int(self.log_text.index("end-1c").split(".")[0])
        if n > LOG_WIDGET_MAX_LINES:
            self.log_text.delete("1.0", f"{n - LOG_WIDGET_MAX_LINES}.0")
        self.log_text.see("end")

    def _drain_events(self):
        while True:
            try:
                kind, data = self.events.get_nowait()
            except queue.Empty:
                return
            if kind == "recording_fault":
                messagebox.showerror(APP_NAME, f"Recording fault: {data.get('reason')}\n\n"
                                               "Data already written is kept. See the log.")
            elif kind == "video_error":
                log.error(f"Chunk {data.get('stem')} could not be verified; its RAW is kept.")
            elif kind == "joined_mixed":
                messagebox.showwarning(
                    APP_NAME, f"Recording {Path(data.get('root', '')).name} is finished as ONE video, but it MIXES "
                              f"GPU- and CPU-encoded parts:\n\n{data.get('file')}\n\nEvery frame was checked. Details: "
                              f"'{MIXED_WARNING_FILE}' in the recording folder, and the 'encoder' column of the CSV.")

    def _update_keep_awake(self):
        want = self.worker.writer_busy() or (self.encoder is not None and self.encoder.pending() > 0)
        # Modern Standby PCs go to standby when the screen switches off: keep
        # it on while recording (it can still be locked).
        display = bool(want and self.worker.is_recording() and self._power.get("modern_standby"))
        state = (want, display)
        if state != self._keep_awake:
            win_keep_awake(want, display)
            self._keep_awake = state
            log.info(("Windows sleep / hibernation blocked while recording or converting (also with the screen "
                      "locked)" + ("; screen kept on (Modern Standby PC)" if display else "") + ".")
                     if want else "Windows sleep allowed again.")
        if self.shutdown_blocker is not None:
            self.shutdown_blocker.set_reason(
                "Recording in progress - shutting down now stops the recording." if self.worker.is_recording() else None)

    def _on_power_event(self, kind: str):
        """Windows is going to sleep / has woken up (sleep cannot be refused
        since Windows Vista; this makes it visible in the recording)."""
        s = self.worker.session
        rec = s is not None and s.accepting
        if kind == "sleep":
            log.critical("THE PC IS GOING TO SLEEP" + (" DURING A RECORDING - frames stop until it wakes up "
                                                        "(lid closed? power button? Start > Sleep?)" if rec else "."))
        else:
            log.warning("The PC woke up from sleep." + (" The camera reconnects; missing frames are counted." if rec else ""))
        if rec:
            try:
                s.q.put(EventItem("pc_sleep" if kind == "sleep" else "pc_resume", "Windows power event"))
            except Exception:
                pass

    # ---------------- buttons -----------------------------------------------

    def _error(self, exc):
        log.error(f"{exc}\n{traceback.format_exc()}")
        messagebox.showerror(APP_NAME, str(exc))

    def _codec(self) -> str:
        return CODEC_BY_LABEL.get(self.codec_var.get(), DEFAULT_CODEC)

    def _save_settings(self, popout_open: bool | None = None):
        st = self.worker.settings
        data = load_user_settings()     # keeps keys the GUI does not own (encoder_speed)
        if self.popout is not None and not self._popout_fullscreen:
            try:
                self._popout_geometry = self.popout.geometry()
            except Exception:
                pass
        data.update({
            "popout_open": (self.popout is not None) if popout_open is None else popout_open,
            "popout_geometry": self._popout_geometry,
            "output_dir": self.output_dir.get(),
            "record_name": self.record_name.get(),
            "exposure_us": st["exposure_us"],
            "gain_db": st["gain_db"],
            "fps": st["fps"],
            "binning": st["binning"][0],
            "binning_mode": st["binning_mode"],
            "roi": list(st["roi"]) if st["roi"] else None,
            "max_duration": self.duration_var.get(),
            "chunk_minutes": self.chunk_var.get(),
            "ram_buffer": self.pool_var.get(),
            "view": self.view_var.get(),
            "show_clipped": bool(self.clip_var.get()),
            "codec": self._codec(),
            "encoder_choice": self._encoder_choice(),
        })
        save_user_settings(data)

    def _auto_connect(self):
        """Connect + live view by itself; keep retrying while the camera is
        missing (unplugged, or the driver not installed)."""
        if self._closing or self._destroyed:
            return
        w = self.worker
        if w.is_acquiring() or w.reconnecting or self._user_stopped_live:
            self._camera_missing = False
            return
        try:
            w.default_grab_dir = Path(self.output_dir.get()) / "snapshots"
            w.start_acquisition()
            self._camera_missing = False
        except Exception as exc:
            self._camera_missing = True
            RL.log("autoconnect", logging.WARNING, f"Camera not available yet ({exc}); retrying.", 60)
            self.root.after(3000, self._auto_connect)

    def connect(self):
        try:
            self.worker.connect()
        except Exception as exc:
            self._error(exc)

    def start_acquisition(self):
        self._user_stopped_live = False
        try:
            self.worker.default_grab_dir = Path(self.output_dir.get()) / "snapshots"
            self.worker.start_acquisition()
            self._camera_missing = False
        except Exception as exc:
            self._error(exc)

    def stop_acquisition(self):
        if self.worker.is_recording():
            if not messagebox.askyesno(APP_NAME, "A recording is running.\n\nStop the RECORDING and the live view?"):
                return
            self.worker.stop_recording("user stopped live view")
        self._user_stopped_live = True
        self.worker.stop_acquisition()

    def start_recording(self):
        try:
            if self.worker.is_recording():
                return
            if not self.worker.is_acquiring():
                self.start_acquisition()
                if not self.worker.is_acquiring():
                    return
            duration = parse_duration(self.duration_var.get())
            if duration <= 0:
                raise ValueError("Max duration must be more than 0.")
            chunk_min = float(self.chunk_var.get())
            if not (MIN_CHUNK_MINUTES <= chunk_min <= MAX_CHUNK_MINUTES):
                raise ValueError(f"Chunk min must be between {MIN_CHUNK_MINUTES:g} and {MAX_CHUNK_MINUTES:g}.")
            pool_txt = self.pool_var.get().strip().lower()
            pool_bytes = auto_pool_bytes() if pool_txt in ("", "auto") else int(float(pool_txt) * 1024 * 1024)

            out_dir = Path(self.output_dir.get())
            fps = self.worker.effective_fps()
            rate = self.worker.width * self.worker.height * fps
            codec = self._codec()
            choice = self._encoder_choice()
            if choice != "cpu" and not CODECS[codec]["lossless"] and not self.gpu_done.wait(30):
                log.warning("GPU check still running after 30 s; this recording uses the CPU.")
            gpu = self.gpu if self.gpu_done.is_set() else None
            ratio = est_ratio(codec, self.encoder.snapshot() if self.encoder else None)
            speed = saved_speed_table()
            ww, hh = self.worker.width, self.worker.height
            enc, preset, _q, _why = choose_encoder(codec, choice, ww, hh, fps, speed, gpu)
            enc_fps = encoder_fps_estimate(codec, speed_key(enc, preset), ww, hh, speed)
            errors, warns = preflight(out_dir, rate, chunk_min * 60, duration, ratio, CODECS[codec]["name"],
                                      fps, enc_fps)
            self._power = power_info()
            warns += power_warnings(self._power)
            for w in warns:
                log.warning("PREFLIGHT: " + w)
            if errors:
                for e in errors:
                    log.error("PREFLIGHT: " + e)
                messagebox.showerror(APP_NAME, "\n\n".join(errors))
                return
            if warns and not messagebox.askyesno(
                APP_NAME, "\n\n".join(warns) + "\n\nStart recording anyway?"
            ):
                return
            self.worker.start_recording(
                out_dir, self.record_name.get().strip() or "experiment",
                duration, chunk_min, pool_bytes, codec, choice, gpu,
            )
            self._save_settings()
            self._update_keep_awake()
        except Exception as exc:
            self._error(exc)

    def stop_recording(self):
        self.worker.stop_recording("user")

    def frame_grab(self):
        self.worker.request_frame_grab()

    def choose_output_dir(self):
        p = filedialog.askdirectory(initialdir=self.output_dir.get(), title="Where should the videos go?")
        if p:
            self.output_dir.set(p)
            self._save_settings()

    def recover_dialog(self):
        if self.encoder is None:
            messagebox.showerror(APP_NAME, "ffmpeg.exe not found; cannot encode.")
            return
        folder = filedialog.askdirectory(initialdir=self.output_dir.get(),
                                         title="Folder with unfinished RAW chunks")
        if not folder:
            return
        exclude = []
        s = self.worker.session
        if s is not None and not s.finished.is_set():
            exclude.append(s.staging)
        pending = find_pending_raw_chunks(Path(folder), exclude)
        joins = [d for d in find_unjoined_sessions(Path(folder)) if self.encoder.submit_join(d)]
        if not pending and not joins:
            messagebox.showinfo(APP_NAME, "No unfinished RAW chunks or unjoined recordings found there.")
            return
        n = self._submit_recovery(pending)
        messagebox.showinfo(APP_NAME, f"{n} RAW chunk(s) queued for encode + verification, "
                                      f"{len(joins)} recording(s) queued for joining into one file.")

    def _submit_recovery(self, paths) -> int:
        n = 0
        with self.encoder.lock:
            self.encoder.declined.clear()     # asked again: an explicit 'finish' overrides 'decide later'
        for p in paths:
            try:
                (p.parent / ACTIVE_MARKER).unlink(missing_ok=True)   # stale after a crash
                if self.encoder.submit(job_from_staged_raw(p)):
                    n += 1
            except Exception as exc:
                log.error(f"Recovery: {p}: {exc}")
        log.info(f"Recovery: {n} RAW chunk(s) queued.")
        return n

    def _startup_recovery_scan(self):
        try:
            out = Path(self.output_dir.get())
            if self.encoder is None or not out.exists():
                return
            joins = [d for d in find_unjoined_sessions(out) if self.encoder.submit_join(d)]
            if joins:
                log.info(f"{len(joins)} finished recording(s) not joined into one file yet; joining now: "
                         + ", ".join(d.name for d in joins))
            pending = find_pending_raw_chunks(out)
            if not pending:
                return
            # Only one copy of the program can run, so these are all leftovers
            # of an earlier run (crash / closed early): finish them, no question.
            log.warning(f"Found {len(pending)} unfinished video chunk(s) under {out}; finishing them now.")
            n = self._submit_recovery(pending)
            if n:
                messagebox.showinfo(
                    APP_NAME,
                    f"{n} video part(s) from an earlier session were not finished yet "
                    "(program closed early or PC crashed).\n\n"
                    "They are being finished now in the background. Nothing was lost.\n"
                    "You can record at the same time.",
                )
        except Exception as exc:
            log.error(f"Start-up recovery scan failed: {exc}")

    # ---------------- camera params -----------------------------------------

    def _no_recording(self, what):
        if self.worker.is_recording():
            raise RuntimeError(f"Do not change {what} during recording.")

    def apply_exposure(self):
        try:
            self._no_recording("exposure")
            self.worker.apply_exposure(float(self.exposure_var.get()))
            self._save_settings()
        except Exception as exc:
            self._error(exc)

    def apply_gain(self):
        try:
            self._no_recording("gain")
            self.worker.apply_gain(float(self.gain_var.get()))
            self._save_settings()
        except Exception as exc:
            self._error(exc)

    def apply_fps(self):
        try:
            self._no_recording("frame rate")
            v = float(self.fps_var.get())
            if v <= 0 or v > 150.0:
                raise ValueError("This recorder is intentionally limited to <= 150 fps.")
            self.worker.apply_fps(v)
            self._save_settings()
        except Exception as exc:
            self._error(exc)

    def _with_acquisition_paused(self, fn):
        was = self.worker.is_acquiring()
        if was:
            self.worker.stop_acquisition()
        try:
            return fn()
        finally:
            if was:
                self.worker.start_acquisition()

    def apply_binning(self):
        try:
            self._no_recording("the resolution")
            b = next(k for k, v in RES_LABELS.items() if v == self.res_var.get())
            mode = self.binmode_var.get()
            self._with_acquisition_paused(lambda: self.worker.set_binning(b, mode))
            self.roi_var.set("ROI: full view")
            self._clear_roi_drawing()
            self._save_settings()
        except Exception as exc:
            self._error(exc)

    # ---------------- ROI drawing -------------------------------------------

    # The selection is kept in CAMERA pixels (same units as the camera's
    # OffsetX/OffsetY/Width/Height at the current resolution), so it can be
    # drawn in either view, at any window size, and typed in the fields.

    def enable_roi_draw(self):
        if self.worker.is_recording():
            self._error(RuntimeError("Do not change the camera ROI during recording."))
            return
        self.roi_draw_enabled = True
        self.roi_drag = None
        for v in self._views():
            v.canvas.configure(cursor="crosshair")
            v.draw_overlay()
        self.roi_var.set("Drag a rectangle on the live view (use POP OUT for a big picture).")

    def _views(self):
        return [v for v in (self.dock_view, self.pop_view) if v is not None]

    def _active_view(self):
        return self.pop_view if self.pop_view is not None else self.dock_view

    def roi_mouse_down(self, view, event):
        if not self.roi_draw_enabled or not view.inside_image(event.x, event.y):
            return
        self.roi_drag = (view, view.cam_from_canvas(event.x, event.y))
        self._set_selection(self.roi_drag[1], self.roi_drag[1])

    def roi_mouse_move(self, view, event):
        if self.roi_drag and self.roi_drag[0] is view:
            view.mouse = (event.x, event.y)
            self._set_selection(self.roi_drag[1], view.cam_from_canvas(event.x, event.y))
            view.draw_overlay()

    def roi_mouse_up(self, view, event):
        if not self.roi_drag or self.roi_drag[0] is not view:
            return
        self._set_selection(self.roi_drag[1], view.cam_from_canvas(event.x, event.y))
        self.roi_drag = None
        self.roi_draw_enabled = False
        for v in self._views():
            v.canvas.configure(cursor="")
            v.draw_overlay()
        if self.roi_sel and (self.roi_sel[2] < 32 or self.roi_sel[3] < 32):
            self.roi_var.set("ROI too small (minimum 32 x 32 pixels): draw again.")
        else:
            self.roi_var.set("ROI selected: adjust the numbers if needed, then APPLY ROI (live view restarts).")

    def _set_selection(self, a, b):
        x1, x2 = sorted((a[0], b[0]))
        y1, y2 = sorted((a[1], b[1]))
        self.roi_sel = (x1, y1, x2 - x1, y2 - y1)
        for k, v in zip("xywh", self.roi_sel):
            self.roi_fields[k].set(str(v))

    def _roi_fields_changed(self, *_):
        try:
            vals = tuple(int(float(self.roi_fields[k].get())) for k in "xywh")
        except ValueError:
            return
        if vals[2] > 0 and vals[3] > 0:
            self.roi_sel = vals
            for v in self._views():
                v.draw_overlay()

    def _clear_roi_drawing(self):
        self.roi_sel = None
        self.roi_drag = None
        self.roi_draw_enabled = False
        for k in self.roi_fields.values():
            k.set("")
        for v in self._views():
            v.canvas.configure(cursor="")
            v.draw_overlay()

    def _selected_roi(self):
        """The ROI to apply, from the number fields (filled by drawing)."""
        try:
            x, y, w, h = (int(float(self.roi_fields[k].get())) for k in "xywh")
        except ValueError:
            raise RuntimeError("Draw an ROI on the live view first (or type x, y, w, h in camera pixels).")
        if w < 32 or h < 32:
            raise RuntimeError("ROI too small (minimum 32 x 32 pixels).")
        if x < 0 or y < 0:
            raise RuntimeError("ROI x and y must be 0 or more.")
        return x, y, w, h

    def update_cursor_info(self, view, x, y):
        p = self._last_preview
        if p is None or not view.inside_image(x, y):
            self.cursor_var.set("")
            return
        cx, cy = view.cam_from_canvas(x, y)
        ix, iy = cx - p.offset_x, cy - p.offset_y
        h, w = p.array.shape
        val = int(p.array[min(iy, h - 1), min(ix, w - 1)])
        self.cursor_var.set(f"cursor x={cx} y={cy} (camera pixels)   recorded value {val}"
                            + ("  CLIPPED" if val == 255 else ""))

    # ---- shared toolbars (main window and pop-out use the same variables) ----

    def _view_controls(self, parent):
        f = ttk.Frame(parent)
        ttk.Label(f, text="View brightness").pack(side="left")
        ttk.Combobox(f, textvariable=self.view_var, values=list(VIEW_CHOICES),
                     state="readonly", width=16).pack(side="left", padx=4)
        ttk.Checkbutton(f, text="red = too bright (clipped)", variable=self.clip_var).pack(side="left", padx=8)
        ttk.Label(f, text="(screen only - the recording is never changed)",
                  foreground="#555555").pack(side="left", padx=4)
        return f

    def _roi_toolbar(self, parent):
        f = ttk.Frame(parent)
        ttk.Button(f, text="DRAW ROI ON LIVE VIEW", command=self.enable_roi_draw).pack(side="left", padx=(0, 4))
        ttk.Button(f, text="APPLY ROI", command=self.apply_drawn_roi).pack(side="left", padx=4)
        ttk.Button(f, text="FULL VIEW", command=self.clear_roi).pack(side="left", padx=4)
        ttk.Label(f, text="  x").pack(side="left")
        for k in "xywh":
            if k != "x":
                ttk.Label(f, text=k).pack(side="left", padx=(6, 0))
            e = ttk.Entry(f, textvariable=self.roi_fields[k], width=6)
            e.pack(side="left", padx=2)
            e.bind("<Return>", self._roi_fields_changed)
            e.bind("<FocusOut>", self._roi_fields_changed)
        ttk.Label(f, text="(camera px)", foreground="#555555").pack(side="left", padx=(2, 10))
        ttk.Label(f, textvariable=self.roi_var).pack(side="left")
        return f

    # ---- pop-out live view --------------------------------------------------

    def toggle_popout(self):
        if self.popout is None:
            self.open_popout()
        else:
            self.close_popout()

    def open_popout(self, geometry: str | None = None):
        if self.popout is not None:
            self.popout.lift()
            return
        top = tk.Toplevel(self.root)
        top.title(f"Live view - {APP_NAME}")
        sw, sh = top.winfo_screenwidth(), top.winfo_screenheight()
        top.geometry(geometry or f"{min(1280, sw - 60)}x{min(900, sh - 100)}+40+40")
        top.minsize(480, 360)
        top.protocol("WM_DELETE_WINDOW", self.close_popout)
        bar1 = ttk.Frame(top, padding=(6, 6, 6, 2))
        bar1.pack(fill="x")
        ttk.Button(bar1, text="START RECORDING", style="Big.TButton",
                   command=lambda: self._from_popout(self.start_recording)).pack(side="left", padx=(0, 4))
        ttk.Button(bar1, text="STOP RECORDING", style="Big.TButton",
                   command=lambda: self._from_popout(self.stop_recording)).pack(side="left", padx=(0, 12))
        ttk.Label(bar1, textvariable=self.pop_status_var, font=("Segoe UI", 11, "bold")).pack(side="left")
        ttk.Button(bar1, text="Back to main window", command=self.close_popout).pack(side="right")
        ttk.Button(bar1, text="Full screen (F11)", command=self.toggle_fullscreen).pack(side="right", padx=4)
        # the same warnings as the main window (in full screen it is hidden)
        self._pop_bar1 = bar1
        self.pop_banner = tk.Label(top, textvariable=self.banner_var, font=("Segoe UI", 12, "bold"),
                                   fg="white", bg="#b00020", anchor="w", padx=10)
        self._pop_banner_shown = False
        bar2 = ttk.Frame(top, padding=(6, 0, 6, 2))
        bar2.pack(fill="x")
        self._view_controls(bar2).pack(side="left")
        bar3 = ttk.Frame(top, padding=(6, 0, 6, 4))
        bar3.pack(fill="x")
        self._roi_toolbar(bar3).pack(side="left")
        ttk.Label(top, textvariable=self.cursor_var, font=("Consolas", 10)).pack(side="bottom", anchor="w", padx=6)
        self.popout = top
        self.pop_view = LiveView(self, top)
        top.bind("<F11>", lambda e: self.toggle_fullscreen())
        top.bind("<Escape>", lambda e: self.toggle_fullscreen(False))
        self.dock_view.show_placeholder("The live view is in its own window.\n\n"
                                        "Click POP OUT again (or close that window) to bring it back here.")
        self._save_settings()
        self.rerender_soon()

    def close_popout(self):
        if self.popout is None:
            return
        try:
            self._popout_geometry = self.popout.geometry() if not self._popout_fullscreen else None
        except Exception:
            pass
        self.toggle_fullscreen(False)
        try:
            self.popout.destroy()
        except Exception:
            pass
        self.popout = None
        self.pop_view = None
        if self.roi_drag:
            self.roi_drag = None
        self.dock_view.canvas.delete("placeholder")
        self._save_settings(popout_open=False)
        self.rerender_soon()

    def toggle_fullscreen(self, on: bool | None = None):
        if self.popout is None:
            return
        on = (not self._popout_fullscreen) if on is None else on
        self._popout_fullscreen = on
        self.popout.attributes("-fullscreen", on)
        self.rerender_soon()

    def _from_popout(self, fn):
        # Message boxes belong to the main window: leave full screen first so
        # none can hide behind the picture.
        self.toggle_fullscreen(False)
        fn()

    def rerender_soon(self):
        """Redraw the last frame after a resize (also when the camera is off)."""
        if self._rerender_pending:
            return
        self._rerender_pending = True

        def go():
            self._rerender_pending = False
            if self._last_preview is not None and not self._destroyed:
                try:
                    self._render(self._last_preview)
                except Exception as exc:
                    RL.log("display", logging.WARNING, f"LIVE DISPLAY ERROR: {exc}", 5)
        self.root.after(30, go)

    def apply_drawn_roi(self):
        try:
            self._no_recording("the camera ROI")
            x, y, w, h = self._selected_roi()
            roi = self._with_acquisition_paused(lambda: self.worker.set_roi(x, y, w, h))
            self.roi_var.set("ROI: x={}, y={}, {}x{}".format(*roi))
            self._clear_roi_drawing()
            self._save_settings()
        except Exception as exc:
            self._error(exc)

    def clear_roi(self):
        try:
            self._no_recording("the camera ROI")
            self._with_acquisition_paused(self.worker.set_full_sensor_roi)
            self.roi_var.set("ROI: full view")
            self._clear_roi_drawing()
            self._save_settings()
        except Exception as exc:
            self._error(exc)

    # ---------------- status ------------------------------------------------

    def after_status(self):
        if self._destroyed:
            return
        try:
            self._drain_log()
            self._drain_events()
            self._drain_mixed()
            w = self.worker
            w.check_max_duration()
            self._update_keep_awake()

            a = w.snapshot_stats()
            s = w.session
            rs = s.snapshot() if s is not None else RecStats()
            e = self.encoder.snapshot() if self.encoder else EncStats()
            pending = self.encoder.pending() if self.encoder else 0
            fps = w.effective_fps() if w.camera is not None else float(w.settings["fps"])
            rate = w.width * w.height * fps

            if w.reconnecting or (w.want_acquisition and not w.is_acquiring()):
                state = "CAMERA LOST - RECONNECTING"
            elif w.is_recording():
                state = "RECORDING"
            elif w.writer_busy():
                state = "FINISHING RAW WRITES"
            elif w.is_acquiring():
                state = "LIVE VIEW (not recording)"
            elif self._camera_missing:
                state = "CAMERA NOT FOUND"
            elif w.is_connected():
                state = "CONNECTED"
            else:
                state = "NO CAMERA"
            if pending and not w.is_recording():
                state += f" - finishing {pending} video part(s)"
            if self._closing:
                state = "CLOSING - " + state
            self.status_var.set(state)
            self.status_label.configure(foreground="#0a7d2c" if w.is_recording() else
                                        ("#b00020" if "LOST" in state or "NOT FOUND" in state else "black"))

            b = w.settings["binning"][0]
            res_txt = "full res" if b == 1 else f"{b}x{b} {w.settings['binning_mode']}"
            self.acq_var.set(
                f"Live {'ON' if w.is_acquiring() else 'OFF'} | {w.width}x{w.height} {res_txt} | "
                f"{fps:.3f} fps ({a.actual_fps:.2f} measured)"
            )
            codec = self._codec()
            ratio_est = est_ratio(codec, e)
            measured = e.ratio(codec) is not None
            try:
                chunk_min = max(MIN_CHUNK_MINUTES, float(self.chunk_var.get()))
            except ValueError:
                chunk_min = DEFAULT_CHUNK_MINUTES
            self.size_var.set(
                f"At {w.width}x{w.height} and {fps:g} fps, {CODECS[codec]['name']}: about "
                f"{rate * 3600 * ratio_est / 1e9:.1f} GB per hour, {rate * 8 * 3600 * ratio_est / 1e9:.0f} GB "
                f"per 8 h ({'measured' if measured else 'estimate'}; noisier pictures give bigger files). "
                f"Extra temporary space while recording: ~{rate * 60 * chunk_min * 3 / 1e9:.0f} GB."
            )
            want_state = "disabled" if w.is_recording() else "readonly"
            for box in (self.codec_box, self.encoder_box):
                if str(box.cget("state")) != want_state:
                    box.configure(state=want_state)
            if self.gpu_var.get() != self._gpu_text:
                self.gpu_var.set(self._gpu_text)
            if s is not None and s.accepting:
                el = (host_ns() - s.start_mono_ns) / 1e9
                self.rec_var.set(f"Recording ON {fmt_hms(el)} / {fmt_hms(s.max_ns / 1e9)} -> {s.root.name}")
            elif s is not None and not s.finished.is_set():
                self.rec_var.set(f"Recording STOPPING - writing {s.pool.used()} buffered frame(s)")
            else:
                self.rec_var.set("Recording OFF")

            live = ("" if not self.live_stats else
                    " | pixels min {} max {} mean {:.0f}".format(*self.live_stats))
            self.frames_var.set(f"Acquired {a.acquired:,} | Recorded {rs.recorded:,}{live}")
            lost_total = a.gaps + a.grab_failures + rs.lost_unwritable
            self.loss_var.set(
                f"LOST {lost_total:,}: in camera {a.camera_drops}, USB {a.transport_drops}, "
                f"incomplete {a.grab_failures}, unwritable {rs.lost_unwritable} | CRC err {a.crc_errors}"
            )
            if self.popout is not None:
                rec_txt = self.rec_var.get().replace("Recording ", "")
                self.pop_status_var.set(f"{state}  |  {rec_txt}  |  LOST {lost_total:,}  |  "
                                        f"{a.actual_fps:.1f} fps  |  {w.width}x{w.height}")
            if s is not None:
                used = s.pool.used()
                self.pool_status_var.set(
                    f"RAM buffer {used}/{s.pool.n} ({100 * used / s.pool.n:.0f}%, "
                    f"{s.pool.n / max(s.fps, 0.1):.0f} s) | peak {s.pool.high_water} | waits {a.pool_waits}"
                )
                self.writer_var.set(
                    f"Disk writer {rs.writer_fps:.0f} fps | {s.writer_state} | {gb(rs.bytes_written):,.1f} GB "
                    f"written | retries {rs.write_retries} | chunks {rs.chunks_closed}"
                )
            else:
                self.pool_status_var.set("RAM buffer: reserved at START RECORDING")
                self.writer_var.set(f"Disk writer idle | data rate when recording {rate / 1e6:.1f} MB/s")
            if a.last_exposure_us is not None or a.last_gain_db is not None:
                exp_txt = "?" if a.last_exposure_us is None else f"{a.last_exposure_us:.0f} us"
                gain_txt = "?" if a.last_gain_db is None else f"{a.last_gain_db:.1f} dB"
                self.cam_var.set(
                    f"Camera exposure {exp_txt}, gain {gain_txt} - FIXED, auto off"
                    + (f" | CHANGED BY ITSELF {a.param_changes}x!" if a.param_changes else " | unchanged")
                )
            self.cam_label.configure(foreground="#b00020" if a.param_changes else "black")
            self.video_var.set(
                f"Videos verified {e.verified_chunks} | waiting {pending} | errors {e.video_errors} | "
                f"recordings joined {e.joined_sessions}"
                + (f" | join errors {e.join_errors}" if e.join_errors else "")
                + (f" | {CODECS[codec]['name']} size {e.ratio(codec):.2%} of RAW" if measured else "")
            )
            self.enc_var.set(f"Encoder: {e.state}" + (f" ({e.last_encode_fps:.0f} fps)" if e.last_encode_fps else ""))

            now = time.monotonic()
            if now - self._disk_t > 2.0:
                self._disk_t = now
                try:
                    self._disk_free = shutil.disk_usage(Path(self.output_dir.get()).anchor or ".").free
                except Exception:
                    self._disk_free = None
            free = self._disk_free
            if free is not None and rate > 0:
                ratio = ratio_est
                self.disk_var.set(
                    f"Disk free {gb(free):.0f} GB = ~{free / (rate * ratio) / 3600:.1f} h of video "
                    f"(~{free / rate / 3600:.1f} h if the encoder falls behind)"
                )
            self.reconnect_var.set(f"Camera lost {a.disconnects}x, reconnected {a.reconnects}x | USB errors "
                                   f"{a.usb_link_errors + a.usb_phy_errors} | camera drop counter "
                                   f"{a.cam_reported_drops}")

            if time.monotonic() - self._power_t > 5.0:
                self._power_t = time.monotonic()
                self._power = power_info()
            banner = ""
            if self._mixed_dialog is not None:
                banner = ("GPU ENCODING FAILED - answer the question window. Frames keep being saved; "
                          "nothing is lost.")
            elif self._power.get("on_battery") and (w.is_recording() or pending):
                banner = (f"ON BATTERY ({self._power.get('battery_percent') or '?'} %) - plug in the charger. At low "
                          "battery Windows hibernates and the recording stops.")
            elif self.encoder is None:
                banner = ("ffmpeg NOT FOUND - recording is disabled. Start the program with "
                          "'START Basler Recorder.bat' in the BaslerRecorder folder.")
            elif self._camera_missing and not w.is_acquiring() and not w.reconnecting:
                banner = ("CAMERA NOT FOUND - check the USB3 cable (PC port, no hub). If it is plugged in, "
                          "the Basler pylon driver may be missing. Retrying every 3 s...")
            elif a.param_changes:
                banner = (f"CAMERA CHANGED EXPOSURE/GAIN BY ITSELF ({a.param_changes}x) - close pylon Viewer "
                          "or any other camera program; details in the log / events.csv.")
            elif s is not None and s.writer_state != "ok" and not s.finished.is_set():
                banner = f"DISK WRITE PROBLEM ({s.writer_state}) - frames held in RAM. Free space / check the drive NOW."
            elif state.startswith("CAMERA LOST") or "CLOSING - CAMERA LOST" in state:
                banner = "CAMERA LOST - reconnecting automatically; recording continues when it returns."
            elif s is not None and not s.finished.is_set() and s.pool.fill_fraction() > 0.5:
                banner = f"RAM buffer {s.pool.fill_fraction():.0%} full - disk too slow for this data rate."
            elif free is not None and free < DISK_RESERVE_BYTES * 2 and (w.writer_busy() or pending):
                banner = f"LOW DISK SPACE: {gb(free):.1f} GB free."
            elif e.state.startswith("waiting: disk"):
                banner = "Encoder waiting for disk space - free space on the recording drive."
            elif pending >= 3 and w.is_recording():
                banner = (f"Encoder behind: {pending} RAW chunks queued. RAW is piling up on disk; "
                          "it catches up after recording if space allows. A smaller ROI or Quarter resolution helps.")
            elif lost_total and w.is_recording():
                banner = f"{lost_total} frame(s) lost so far - see events.csv / log."
            self.banner_var.set(banner)
            self.banner.configure(bg="#b00020" if banner else self.root.cget("bg"))
            if bool(banner) != self._banner_shown:
                if banner:
                    self.banner.pack(fill="x", padx=8, after=self._top_frame)
                else:
                    self.banner.pack_forget()
                self._banner_shown = bool(banner)
            if self.popout is not None and bool(banner) != self._pop_banner_shown:
                if banner:
                    self.pop_banner.pack(fill="x", padx=6, after=self._pop_bar1)
                else:
                    self.pop_banner.pack_forget()
                self._pop_banner_shown = bool(banner)
        except Exception:
            RL.log("status_err", logging.ERROR, "Status update error:\n" + traceback.format_exc(), 10)
        self.root.after(STATUS_UPDATE_MS, self.after_status)

    # ---------------- display -----------------------------------------------

    def after_display(self):
        if self._destroyed:
            return
        try:
            self.worker.request_preview()
            p = self.worker.take_preview()
            if p is not None and p is not self._last_preview:
                self._last_preview = p
                self._render(p)
        except Exception as exc:
            RL.log("display", logging.WARNING, f"LIVE DISPLAY ERROR: {exc}", 5)
        interval = DISPLAY_UPDATE_MS_RECORDING if self.worker.is_recording() else DISPLAY_UPDATE_MS
        self.root.after(interval, self.after_display)

    def _render(self, p: FramePacket):
        """Show the frame with a FIXED brightness mapping chosen by the user
        (never adapted per frame, so what you see changes only when the light
        in the scene changes). Only the visible view is drawn (the pop-out
        when it is open), so a big window costs no extra work twice. Scaling
        uses cv2, which releases the GIL."""
        img = p.array
        sub = img[::4, ::4]
        hist = np.bincount(sub.ravel(), minlength=256)
        nz = np.flatnonzero(hist)
        self.live_stats = (int(nz[0]), int(nz[-1]), float((hist * np.arange(256)).sum() / max(1, hist.sum())))
        if ImageTk is None:
            RL.log("no_pil", logging.WARNING, "Pillow missing: live view disabled.", 3600)
            return
        self._active_view().render(p, VIEW_CHOICES.get(self.view_var.get(), 1), bool(self.clip_var.get()))

    # ---------------- close -------------------------------------------------

    def on_close(self):
        if self._closing:
            if messagebox.askyesno(APP_NAME, "Close NOW?\n\nNothing is lost: the unfinished video parts "
                                             "are finished automatically next time the program starts."):
                self._finish_close()
            return
        if self.worker.is_recording():
            if not messagebox.askyesno(APP_NAME, "A recording is running.\n\nSTOP the recording and close?"):
                return
            self.worker.stop_recording("application closing")
        self._save_settings()
        self._closing = True
        self._close_wait_writer()

    def _close_wait_writer(self):
        # The writer only has to empty the RAM buffer: seconds, not minutes.
        if self.worker.writer_busy():
            self.root.after(200, self._close_wait_writer)
            return
        self.worker.stop_acquisition()
        n = self.encoder.pending() if self.encoder else 0
        if n:
            ans = messagebox.askyesnocancel(
                APP_NAME,
                f"{n} video part(s) are still being converted and checked.\n\n"
                "YES = wait, close by itself when finished (recommended)\n"
                "NO = close now (nothing is lost: they are finished automatically\n"
                "        the next time the program starts)\n"
                "CANCEL = keep the program open",
            )
            if ans is None:
                self._closing = False
                return
            if ans:
                self._close_wait_encoder()
                return
        self._finish_close()

    def _close_wait_encoder(self):
        if self.encoder and self.encoder.pending():
            self.root.after(500, self._close_wait_encoder)
            return
        self._finish_close()

    def _finish_close(self):
        try:
            if self.popout is not None:
                self.popout.destroy()
                self.popout = self.pop_view = None
        except Exception:
            pass
        try:
            self.worker.close()
            if self.encoder:
                self.encoder.shutdown(kill=True)
            s = self.worker.session
            if s is not None and s.writer is not None and s.writer.thread is not None:
                s.writer.thread.join(timeout=WRITER_GIVE_UP_AFTER_STOP_S + 10)
        except Exception:
            log.error("Close error:\n" + traceback.format_exc())
        win_keep_awake(False)
        log.info("Application closed.")
        self._destroyed = True
        self.root.destroy()


# ---------------------------------------------------------------------------
# Headless recovery + entry point
# ---------------------------------------------------------------------------

def run_timing_report_cli(folder: Path, fps: float | None, log_dir: Path) -> int:
    """--timing-report: after-the-fact check of capture timing. Needs nothing
    but the metadata CSVs, so it also works on a recording copied off this PC,
    and on one that was never joined (then it reads the chunk CSVs, including
    the ones still in raw_staging)."""
    setup_logging(log_dir, gui=False)
    folder = Path(folder)
    roots = []
    if metadata_csv_paths(folder):
        roots = [folder]
    else:
        roots = sorted(d for d in folder.iterdir() if d.is_dir() and metadata_csv_paths(d))
    if not roots:
        log.error(f"No per-frame metadata CSV found under {folder}.")
        return 2
    bad = 0
    for d in roots:
        try:
            res = run_timing_report(d, fps)
            print(timing_report_text(d, res))
            if res.get("problems"):
                bad += 1
        except Exception as exc:
            log.error(f"{d.name}: timing report failed: {exc}")
            bad += 1
    return 1 if bad else 0


def run_recovery_cli(folder: Path, log_dir: Path, mixed: str = "ask") -> int:
    setup_logging(log_dir, gui=False)
    tools = detect_ffmpeg_tools()
    if not tools["ffmpeg"]:
        log.error("ffmpeg not found (PATH or <env>\\Library\\bin).")
        return 2
    pending = find_pending_raw_chunks(folder)
    unjoined = find_unjoined_sessions(folder)
    log.info(f"Recovery: {len(pending)} unfinished RAW chunk(s), {len(unjoined)} recording(s) to join "
             f"under {folder}")
    if not pending and not unjoined:
        return 0
    enc = ChunkEncoder(tools, mixed_policy={"ask": "console", "cpu": "cpu", "keep": "keep"}.get(mixed, "keep"))
    for d in unjoined:
        enc.submit_join(d)
    for p in pending:
        try:
            (p.parent / ACTIVE_MARKER).unlink(missing_ok=True)
            enc.submit(job_from_staged_raw(p))
        except Exception as exc:
            log.error(f"{p}: {exc}")
    try:
        while enc.pending():
            time.sleep(1.0)
    except KeyboardInterrupt:
        log.warning("Interrupted: encoder stopped; RAW chunks are kept.")
        enc.shutdown(kill=True)
        return 130
    enc.shutdown(kill=False)
    st = enc.snapshot()
    remaining = find_pending_raw_chunks(folder)
    log.info(f"Recovery finished: verified {st.verified_chunks}, errors {st.video_errors}, "
             f"RAW chunks still present {len(remaining)}, recordings joined {st.joined_sessions}, "
             f"join errors {st.join_errors}")
    return 0 if not remaining and not st.join_errors else 1


def machine_id() -> str:
    import platform
    return f"{platform.node()}|{platform.processor()}|{os.cpu_count()}"


def saved_speed_table() -> dict | None:
    """The encoder speed table CHECK this PC measured, if it was measured on
    THIS PC (the portable folder is copied between PCs)."""
    t = load_user_settings().get("encoder_speed")
    return t if isinstance(t, dict) and t.get("machine") == machine_id() else None


def _synthetic_raw(path: Path, w: int, h: int, n: int):
    """Noisy IR-like frames with a moving bright blob."""
    rng = np.random.default_rng(0)
    yy, xx = np.mgrid[0:h, 0:w]
    bg = 70 + 40 * np.exp(-((xx - w / 2) ** 2 + (yy - h / 2) ** 2) / (2 * (0.35 * w) ** 2))
    r2 = (0.03 * w) ** 2
    with open(path, "wb") as f:
        for i in range(n):
            img = bg.copy()
            cx, cy = w * (0.2 + 0.6 * i / max(n, 1)), h * (0.5 + 0.2 * np.sin(i / 15))
            img[(xx - cx) ** 2 + (yy - cy) ** 2 < r2] = 190
            f.write(np.clip(img + rng.normal(0, 3, (h, w)), 0, 255).astype(np.uint8).tobytes())


def _encoder_speed_test(ffmpeg: str, w: int, h: int, configs, n: int = 90, raw: Path | None = None) -> dict:
    """Encode + decode n frames exactly like a real chunk, for each
    (codec, preset[, encoder, quality]); returns {(codec, preset[, ...]):
    frames/s for the pair} (what the camera's fps must stay under)."""
    import tempfile
    flags = (CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS) if IS_WINDOWS else 0
    out = {}
    with tempfile.TemporaryDirectory() as td:
        mkv = Path(td) / "t.mkv"
        if raw is None:
            raw = Path(td) / "t.raw"
            _synthetic_raw(raw, w, h, n)
        for cfg in configs:
            codec, preset = cfg[0], cfg[1]
            encoder = cfg[2] if len(cfg) > 2 else ""
            crf = cfg[3] if len(cfg) > 3 else CODECS[codec]["crf"]
            best = 0.0
            for _ in range(2):  # best of two: the first run can be slowed by an antivirus scan
                t0 = time.perf_counter()
                subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-f", "rawvideo",
                                "-pix_fmt", "gray", "-video_size", f"{w}x{h}", "-framerate", "30", "-i", str(raw),
                                "-frames:v", str(n), *encoder_args(codec, preset, crf, w, h, encoder),
                                "-threads", str(os.cpu_count() or 4), "-f", "matroska", str(mkv)],
                               check=True, creationflags=flags)
                subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(mkv),
                                "-f", "rawvideo", "-pix_fmt", "gray", "-"], check=True,
                               stdout=subprocess.DEVNULL, creationflags=flags)
                best = max(best, n / (time.perf_counter() - t0))
            out[tuple(cfg)] = best
    return out


def gpu_names() -> list[str]:
    """Graphics chips Windows reports (for information only; what counts is
    whether the GPU encoder passes probe_gpu_encoders)."""
    if not IS_WINDOWS:
        return []
    try:
        cp = subprocess.run(["powershell", "-NoProfile", "-Command",
                             "(Get-CimInstance Win32_VideoController).Name"],
                            capture_output=True, text=True, timeout=20, creationflags=CREATE_NO_WINDOW)
        return [x.strip() for x in cp.stdout.splitlines() if x.strip()]
    except Exception:
        return []


def run_bench(src: Path, frames: int = 900) -> int:
    """Try codec settings on REAL footage (an FFV1 chunk = bit-exact source,
    or a RAW chunk) and print size per 8 h + quality, to choose the CRF."""
    import tempfile
    src = Path(src)
    tools = detect_ffmpeg_tools()
    ff = tools["ffmpeg"]
    if not ff:
        print("ffmpeg not found.")
        return 2
    if not src.is_file():
        print(f"Not a file: {src}")
        return 2
    flags = (CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS) if IS_WINDOWS else 0
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        if src.suffix.lower() == ".raw":
            job = job_from_staged_raw(src)
            w, h, fps = job.width, job.height, job.fps
            raw = src
            lossless_src = True
        else:
            cp = subprocess.run([ff, "-hide_banner", "-i", str(src)], capture_output=True, text=True,
                                errors="replace", creationflags=flags)
            m = re.search(r"Video: (\w+).*?, (\d{2,5})x(\d{2,5})", cp.stderr)
            if not m:
                print(f"Cannot read the video size of {src}")
                return 2
            lossless_src = m.group(1) in ("ffv1", "rawvideo")
            w, h = int(m.group(2)), int(m.group(3))
            mf = re.search(r"([\d.]+) fps", cp.stderr)
            fps = float(mf.group(1)) if mf else DEFAULT_FPS
            raw = td / "src.raw"
            print(f"Decoding up to {frames} frames of {src.name} ...", flush=True)
            subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-map", "0:v:0",
                            "-frames:v", str(frames), "-f", "rawvideo", "-pix_fmt", "gray", str(raw)],
                           check=True, creationflags=flags)
        fb = w * h
        n = min(frames, raw.stat().st_size // fb)
        if n < 30:
            print("Fewer than 30 frames: too short for a useful test.")
            return 2
        secs_8h = 8 * 3600
        print(f"\n{src.name}: {w}x{h} at {fps:g} fps, testing {n} frames ({n / fps:.0f} s of video)"
              + ("" if lossless_src else "\nWARNING: the source is already lossy; quality numbers are optimistic."))
        speed = saved_speed_table()
        configs = [("FFV1", "", None, "")]
        for c, crfs in (("H265", (16, 18, 20, 22, 24)), ("H264", (18, 20, 22))):
            p, _ = choose_preset(c, w, h, fps, speed)
            configs += [(c, CODECS[c]["lib"], crf, p) for crf in crfs]
        print("Checking GPU encoders ...", flush=True)
        gpu = probe_gpu_encoders(ff)
        for c in ("H265", "H264"):
            g = gpu.get(c)
            if g:
                q0 = g["quality"]
                configs += [(c, g["encoder"], q, g["preset"]) for q in (q0 - 4, q0, q0 + 4)]
        print(f"\n{'codec':6} {'encoder':11} {'Q':>4} {'preset':9} {'GB / 8 h':>9} {'% of RAW':>9} {'PSNR min':>9} "
              f"{'PSNR mean':>9} {'max err':>8} {'enc fps':>8}")
        out = td / "t.mkv"
        for codec, encoder, crf, preset in configs:
            args = encoder_args(codec, preset, crf, w, h, encoder)
            t0 = time.perf_counter()
            subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray",
                            "-video_size", f"{w}x{h}", "-framerate", f"{fps:.6f}", "-i", str(raw),
                            "-frames:v", str(n), "-fps_mode", "passthrough", *args,
                            "-threads", str(os.cpu_count() or 4), "-f", "matroska", str(out)],
                           check=True, creationflags=flags)
            enc_fps = n / (time.perf_counter() - t0)
            size = out.stat().st_size
            proc = subprocess.Popen([ff, "-hide_banner", "-loglevel", "error", "-i", str(out), "-map", "0:v:0",
                                     "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"],
                                    stdout=subprocess.PIPE, creationflags=flags)
            dbuf, rbuf = bytearray(fb), bytearray(fb)
            dmv, rmv = memoryview(dbuf), memoryview(rbuf)
            ps, mx, got = [], 0, 0
            with open(raw, "rb") as rf:
                for _ in range(n):
                    if read_exact(proc.stdout, dmv) != fb or read_exact(rf, rmv) != fb:
                        break
                    p, _b, m = frame_quality(dmv, rmv)
                    ps.append(p)
                    mx = max(mx, m)
                    got += 1
            proc.stdout.close()
            proc.wait()
            note = "" if got == n else f"  ONLY {got} FRAMES DECODED"
            gb8 = size / n * fps * secs_8h / 1e9
            print(f"{CODECS[codec]['name']:6} {encoder:11} {('-' if crf is None else f'{crf:g}'):>4} {(preset or '-'):9} "
                  f"{gb8:9.2f} {size / (n * fb):9.2%} {min(ps):9.1f} {sum(ps) / len(ps):9.1f} {mx:8d} "
                  f"{enc_fps:8.0f}{note}", flush=True)
    print(f"\nCurrent defaults: H.265 CRF {H265_CRF:g}, H.264 CRF {H264_CRF:g} (H265_CRF / H264_CRF at the top "
          f"of the program); GPU quality values in GPU_QUALITY. PSNR is against the noisy RAW, so ~36-42 dB "
          f"mostly means 'noise removed'. "
          f"Lower CRF = closer to the RAW and bigger. 'max err' is the worst single pixel. Look at the "
          f"files in a player too; the recorder refuses any chunk below {MIN_FRAME_PSNR_DB:g} dB.")
    return 0


def run_self_check() -> int:
    """Plain-language check of this PC (CHECK this PC.bat). Exit code 1 only
    if recording cannot work at all; a missing camera is a warning."""
    ok = True

    def line(status, what, detail=""):
        print(f"  [{status:^4}] {what}" + (f": {detail}" if detail else ""), flush=True)

    print(f"{APP_NAME} - checking this PC\n")
    line("OK", "Python", f"{sys.version.split()[0]}  ({sys.executable})")
    line("OK", "numpy / opencv", f"{np.__version__} / {cv2.__version__}")
    if Image is None or ImageTk is None:
        line("WARN", "Pillow", "missing - the live picture will not show")

    tools = detect_ffmpeg_tools()
    if not tools["ffmpeg"]:
        line("FAIL", "ffmpeg (video encoder)", "NOT FOUND - recording is impossible")
        ok = False
    else:
        line("OK", "ffmpeg (video encoder)", tools["ffmpeg_version"])
        w, h = 2064 // DEFAULT_BINNING, 1552 // DEFAULT_BINNING
        need = PRESET_SPEED_MARGIN * DEFAULT_FPS
        names = gpu_names()
        line("OK", "graphics chip(s)", ", ".join(names) or "unknown")
        print("         checking the GPU encoders (test encode + picture check) ...", flush=True)
        gpu = probe_gpu_encoders(tools["ffmpeg"])
        for c in ("H265", "H264"):
            g = gpu.get(c)
            line("OK" if g else "INFO", f"GPU encoder {CODECS[c]['name']}",
                 f"{g['vendor']} {g['encoder']} works (picture checked)" if g else
                 "none works - the CPU encodes (fine if the CPU is fast enough)")
        for note in gpu.get("_notes", []):
            print(f"           - {note}", flush=True)
        print(f"         measuring encoder speed at {w}x{h} (Half), about 1-2 minutes ...", flush=True)
        try:
            configs = [("FFV1", "")] + [(c, p) for c in ("H265", "H264") for p in LOSSY_PRESETS]
            configs += [(c, gpu[c]["preset"], gpu[c]["encoder"], gpu[c]["quality"])
                        for c in ("H265", "H264") if gpu.get(c)]
            res = _encoder_speed_test(tools["ffmpeg"], w, h, configs)
            table = {"machine": machine_id(), "pixels": w * h,
                     "measured_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     "gpu": {c: gpu.get(c) for c in ("H265", "H264")}}
            for cfg, v in res.items():
                key = speed_key(cfg[2], cfg[1]) if len(cfg) > 2 else (cfg[1] or "-")
                table.setdefault(cfg[0], {})[key] = round(v, 1)
            for c in ("H265", "H264", "FFV1"):
                speeds = table[c]
                if CODECS[c]["lossless"]:
                    v = speeds["-"]
                    line("OK" if v >= need else "WARN", f"{CODECS[c]['name']} speed (Half)",
                         f"{v:.0f} frames/s for convert + check (camera makes {DEFAULT_FPS:g}/s)"
                         + ("" if v >= need else " - too slow to keep up live; the backlog is finished after recording"))
                    continue
                enc, p, _q, why = choose_encoder(c, "auto", w, h, DEFAULT_FPS, table, gpu)
                v = speeds.get(speed_key(enc, p), 0)
                good = v >= need
                line("OK" if good else "WARN", f"{CODECS[c]['name']} speed (Half)",
                     ", ".join(f"{k} {x:.0f}" for k, x in speeds.items()) + " frames/s -> Auto uses "
                     + (f"the GPU ({enc})" if is_gpu_encoder(enc) else f"the CPU, preset '{p}'")
                     + ("" if good else " - too slow to keep up live; the backlog is finished after recording"))
            data = load_user_settings()
            data["encoder_speed"] = table
            save_user_settings(data)
            line("OK", "encoder settings saved", str(settings_path()))
        except Exception as exc:
            line("FAIL", "ffmpeg encoder test", str(exc))
            ok = False

    if pylon is None:
        line("FAIL", "pypylon (camera library)", "missing")
        ok = False
    else:
        try:
            devs = pylon.TlFactory.GetInstance().EnumerateDevices()
        except Exception as exc:
            devs = []
            line("WARN", "camera search failed", str(exc))
        if not devs:
            line("WARN", "camera", "NOT FOUND. Plug it into a blue USB3 port on the PC (no hub). If it is "
                                   "plugged in, install the Basler pylon software (it contains the USB driver).")
        for d in devs:
            good = d.GetModelName() == CAMERA_MODEL
            line("OK" if good else "WARN", "camera",
                 f"{d.GetModelName()} serial {d.GetSerialNumber()}" + ("" if good else f" (expected {CAMERA_MODEL})"))

    avail = available_ram_bytes()
    if avail is not None:
        line("OK" if avail > 1.5e9 else "WARN", "free RAM",
             f"{avail / 1e9:.1f} GB" + ("" if avail > 1.5e9 else " - close other programs before recording"))
    rate_half = (2064 // 2) * (1552 // 2) * DEFAULT_FPS
    chunk_tmp = rate_half * DEFAULT_CHUNK_MINUTES * 60 * 3          # RAW chunks waiting
    need8h = rate_half * 8 * 3600 * est_ratio(DEFAULT_CODEC) + chunk_tmp
    need8h_ffv1 = rate_half * 8 * 3600 * est_ratio("FFV1") + chunk_tmp
    for root, free in fixed_drives():
        line("OK" if free > need8h else "WARN", f"disk {root}",
             f"{free / 1e9:.0f} GB free (8 h at Half resolution needs ~{need8h / 1e9:.0f} GB with "
             f"{CODECS[DEFAULT_CODEC]['name']}, up to ~{need8h_ffv1 / 1e9:.0f} GB with FFV1)")
    if windows_restart_pending():
        line("WARN", "Windows Update", "a RESTART is pending - restart the PC before a long recording")
    pw = power_info()
    line("OK", "sleep / hibernation", "blocked by the program while recording or converting (also with the "
                                      "screen locked); a shutdown/restart is held with 'Recording in progress'")
    if pw.get("modern_standby"):
        line("INFO", "Modern Standby PC", "the screen is kept on while recording (locking it is fine)")
    if pw.get("on_battery") is not None:
        line("WARN" if pw["on_battery"] else "OK", "power",
             f"on BATTERY ({pw.get('battery_percent')} %) - plug in for long recordings" if pw["on_battery"]
             else "on mains power")
    if pw.get("lid_present"):
        a = pw.get("lid_action_ac")
        line("WARN" if a in (1, 2, 3) else "OK", "laptop lid (on charger)",
             f"closing it makes the PC {_LID_ACTIONS.get(a, '?').upper()} and STOPS a recording - keep it open or "
             "set 'When I close the lid: Do nothing' in Power Options" if a in (1, 2, 3) else "closing it does nothing")
    print("\nRESULT: " + ("OK - this PC can record." if ok else "PROBLEM - see the FAIL lines above."))
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=APP_NAME)
    ap.add_argument("--recover", metavar="FOLDER",
                    help="encode + verify unfinished RAW chunks under FOLDER (no GUI/camera), then exit")
    ap.add_argument("--self-check", action="store_true",
                    help="check camera, ffmpeg, RAM and disks, measure encoder speed, then exit")
    ap.add_argument("--bench", metavar="VIDEO",
                    help="try H.265 / H.264 / FFV1 settings on a real chunk (FFV1 .mkv or .raw): "
                         "size per 8 h and quality, then exit")
    ap.add_argument("--frames", type=int, default=900, help="frames used by --bench (default 900)")
    ap.add_argument("--mixed", choices=("ask", "cpu", "keep"), default="ask",
                    help="--recover only: if a recording's GPU encoder does not work here, ask in the terminal "
                         "(default; 'keep' when there is no terminal), encode the rest on the CPU (merged "
                         "video tagged MIXED-ENCODERS), or keep the RAW")
    ap.add_argument("--timing-report", metavar="FOLDER",
                    help="read the per-frame metadata of the recording(s) under FOLDER and write "
                         "timing_report.txt / .json and a Matroska v2 timestamp file: measured frame "
                         "rate, clock drift, capture jitter and every dropped frame, then exit")
    ap.add_argument("--fps", type=float, default=None,
                    help="--timing-report only: nominal frame rate to compare against "
                         "(default: what the recording itself says)")
    ap.add_argument("--log-dir", default=str(Path(__file__).resolve().parent / "logs"),
                    help="where session logs go (default: ./logs next to this script)")
    args = ap.parse_args(argv)

    if args.timing_report:
        return run_timing_report_cli(Path(args.timing_report), args.fps, Path(args.log_dir))
    if args.self_check:
        return run_self_check()
    if args.bench:
        return run_bench(Path(args.bench), max(30, args.frames))
    if args.recover:
        return run_recovery_cli(Path(args.recover), Path(args.log_dir), args.mixed)

    win_set_dpi_awareness()                     # must precede Tk()
    if not win_single_instance():
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(APP_NAME, "The recorder is already running (look in the taskbar).")
        return 0
    log_path = setup_logging(Path(args.log_dir), gui=True)
    if win_set_priority_class(HIGH_PRIORITY_CLASS):
        log.info("Process priority: HIGH (ffmpeg runs below normal).")
    root = tk.Tk()
    App(root, log_path)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
