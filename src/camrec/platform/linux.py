"""Linux logind inhibitor and service capability checks."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time

from camrec.platform.base import OK, ServiceStatus, degraded, unavailable


def logind_available() -> bool:
    exe = shutil.which("systemd-inhibit")
    if exe is None:
        return False
    try:
        # Listing another process's inhibitors does not prove this user may hold one.
        return subprocess.run([exe, "--what=sleep:idle", "--mode=block", "--who=camrec",
                               "--why=capability-check", "true"], capture_output=True,
                              timeout=3, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def statuses() -> dict[str, ServiceStatus]:
    logind = logind_available()
    return {
        "keep_awake": OK if logind else unavailable("systemd-logind inhibitor is not available"),
        "shutdown_hold": degraded("shutdown can be delayed only when logind and policy permit; no guarantee"),
        "priority": degraded("realtime scheduling needs privileges; normal priority is used"),
        "child_lifetime": degraded("child lifetime follows process groups; no cgroup ownership guarantee"),
        "pause_encoder": OK,
        "lock_ram": degraded("mlock may be limited by RLIMIT_MEMLOCK"),
        "available_ram": OK,
        "preallocate": OK if hasattr(os, "posix_fallocate") else degraded("posix_fallocate unavailable"),
        "durable_write": OK,
        "filesystem_check": degraded("filesystem type and mount safety are checked when a path is chosen"),
        "os_drive_reserve": OK,
        "single_instance": OK,
        "restart_pending": unavailable("Linux has no uniform restart-pending API"),
        "power": degraded("power supply and lid policy vary by machine"),
        "gpu_names": degraded("GPU enumeration depends on installed vendor tools"),
        "usb_topology": OK if os.path.isdir("/sys/bus/usb/devices") else unavailable("USB sysfs unavailable"),
        "camera_access": degraded("camera access depends on udev rules and device permissions"),
    }


class LogindInhibitor:
    def __init__(self):
        exe = shutil.which("systemd-inhibit")
        if exe is None:
            raise RuntimeError("systemd-inhibit is not installed")
        self.proc = subprocess.Popen(
            [exe, "--what=sleep:idle", "--mode=block", "--who=camrec", "--why=recording video",
             sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.1)
        if self.proc.poll() is not None:
            raise RuntimeError("systemd-logind refused the sleep inhibitor")

    def release(self) -> None:
        if self.proc.stdin is not None:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=3)
