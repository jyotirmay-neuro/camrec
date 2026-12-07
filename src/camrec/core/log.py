"""The recorder's logger and the rate limiter for repeated warnings (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import logging
import logging.handlers
import queue
import threading
import time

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
