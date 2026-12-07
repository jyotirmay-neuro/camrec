"""Windows service capability report and keep-awake handle."""

from __future__ import annotations

import ctypes
import threading

from camrec.platform.base import OK, ServiceStatus, degraded
from camrec.platform.compat import win_keep_awake


def statuses() -> dict[str, ServiceStatus]:
    return {
        "keep_awake": OK,
        "shutdown_hold": degraded("a GUI window can hold WM_QUERYENDSESSION; headless mode has no window"),
        "priority": OK,
        "child_lifetime": OK,
        "pause_encoder": OK,
        "lock_ram": degraded("VirtualLock may be limited by the process working-set quota"),
        "available_ram": OK,
        "preallocate": OK,
        "durable_write": OK,
        "filesystem_check": degraded("filesystem type is checked for each selected output path"),
        "os_drive_reserve": OK,
        "single_instance": OK,
        "restart_pending": OK,
        "power": OK,
        "gpu_names": degraded("GPU enumeration depends on installed vendor tools"),
        "usb_topology": degraded("per-controller USB topology is not available through this route"),
        "camera_access": degraded("driver and permission state is checked when opening a camera"),
    }


class WindowsKeepAwake:
    def __init__(self):
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.ok = False

        def run():
            kernel = ctypes.WinDLL("kernel32")
            kernel.SetThreadExecutionState.argtypes = [ctypes.c_uint]
            kernel.SetThreadExecutionState.restype = ctypes.c_uint
            self.ok = bool(kernel.SetThreadExecutionState(0x80000001))  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
            if self.ok:
                win_keep_awake(True, reason="camrec recording")
            self.ready.set()
            self.stop.wait()
            if self.ok:
                win_keep_awake(False)

        self.thread = threading.Thread(target=run, name="CamrecKeepAwake", daemon=True)
        self.thread.start()
        self.ready.wait(3)
        if not self.ok:
            self.release()
            raise RuntimeError("Windows keep-awake call failed")

    def release(self) -> None:
        self.stop.set()
        self.thread.join(timeout=3)
