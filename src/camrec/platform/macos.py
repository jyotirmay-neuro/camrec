"""macOS service capability report and caffeinate handle."""

from __future__ import annotations

import shutil
import subprocess

from camrec.platform.base import OK, ServiceStatus, degraded, unavailable


def statuses() -> dict[str, ServiceStatus]:
    return {
        "keep_awake": OK if shutil.which("caffeinate") else unavailable("caffeinate is not installed"),
        "shutdown_hold": unavailable("macOS does not let this app hold shutdown"),
        "priority": degraded("realtime priority is not requested"),
        "child_lifetime": degraded("child processes are stopped on normal exit"),
        "pause_encoder": OK,
        "lock_ram": degraded("mlock is subject to OS quotas"),
        "available_ram": OK,
        "preallocate": degraded("no guaranteed physical preallocation"),
        "durable_write": degraded("F_FULLFSYNC may be unavailable on the target volume"),
        "filesystem_check": degraded("volume suitability checked when an output path is chosen"),
        "os_drive_reserve": OK,
        "single_instance": OK,
        "restart_pending": unavailable("no uniform restart-pending API"),
        "power": degraded("lid-close and power policy can override caffeinate"),
        "gpu_names": degraded("GPU enumeration is best effort"),
        "usb_topology": degraded("per-controller USB topology not available"),
        "camera_access": degraded("device access checked on camera open"),
    }


class Caffeinate:
    def __init__(self):
        self.proc = subprocess.Popen(["caffeinate", "-i"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def release(self) -> None:
        self.proc.terminate()
        self.proc.wait(timeout=3)
