"""Cumulative RAM-pool locking for every live recording in this process (plan §7.2 "RAM").

v5.4 set the process working-set minimum from the pool being locked *now*, so with several cameras only the
last pool stayed guaranteed. Here the minimum is base + every live pool + headroom, recomputed on every lock
and release; each pool is then VirtualLocked. Windows only (elsewhere every pool reports "unlocked").
"""

from __future__ import annotations

import threading
from collections.abc import Sequence

import numpy as np

from camrec.platform.compat import win_set_working_set, win_virtual_lock, win_working_set

HEADROOM_BYTES = 64 * 1024 * 1024      # code, stacks and small allocations on top of the pools
MAX_EXTRA_BYTES = 512 * 1024 * 1024


class RamBudget:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pools: dict[str, list[np.ndarray]] = {}
        self._base: tuple[int, int] | None = None

    def total(self) -> int:
        with self._lock:
            return sum(a.nbytes for arrs in self._pools.values() for a in arrs)

    def _apply(self) -> bool:
        if self._base is None:
            self._base = win_working_set()
            if self._base is None:
                return False
        total = sum(a.nbytes for arrs in self._pools.values() for a in arrs)
        new_min = self._base[0] + total + HEADROOM_BYTES
        new_max = max(self._base[1], new_min) + MAX_EXTRA_BYTES
        return win_set_working_set(new_min, new_max)

    def lock(self, key: str, arrays: Sequence[np.ndarray]) -> int:
        """Register a pool and lock it; returns the bytes locked (all of them, some, or 0)."""
        with self._lock:
            self._pools[key] = list(arrays)
            if not self._apply():
                return 0
            locked = 0
            for a in arrays:
                if not win_virtual_lock(a):
                    break
                locked += a.nbytes
            return locked

    def release(self, key: str) -> None:
        """Unlock a finished pool and shrink the working-set minimum back."""
        with self._lock:
            arrays = self._pools.pop(key, None)
            if arrays is None:
                return
            for a in arrays:
                win_virtual_lock(a, lock=False)
            if self._base is not None:
                self._apply()


ram_budget = RamBudget()
