"""The locked RAM frame pool and the append-only file with rollback (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import errno
import os
import queue
from pathlib import Path

import numpy as np

from camrec.platform.compat import win_preallocate

# ---------------------------------------------------------------------------
# RAM pool + append-only file
# ---------------------------------------------------------------------------

class FramePool:
    """Fixed set of frame buffers, allocated and touched when recording
    starts. Running out of RAM is detected up front, never mid-recording,
    and steady-state recording allocates nothing."""

    def __init__(self, n_frames: int, height: int, width: int, *, dtype=np.uint8, channels: int = 1):
        self.shape = (height, width, channels) if channels > 1 else (height, width)
        self.dtype = np.dtype(dtype)
        self.frame_bytes = height * width * channels * self.dtype.itemsize
        self.buffers = []
        for _ in range(n_frames):
            b = np.empty(self.shape, dtype=self.dtype)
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
