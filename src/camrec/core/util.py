"""Small helpers: time formatting, durable JSON, file utilities (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import csv
import errno
import io
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from camrec.platform.compat import IS_WINDOWS, WIN_DISK_FULL_ERRORS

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
