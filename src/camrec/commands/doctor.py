"""Print OS-specific setup commands; dry-run never changes the machine."""

from __future__ import annotations

import sys


def run(args) -> int:
    if args.target != "linux":
        print(f"camrec doctor {args.target}: no automated setup; run camrec self-check", file=sys.stderr)
        return 2
    print("Linux Basler setup (inspect before running):")
    print("  sudo sh -c 'echo 1000 > /sys/module/usbcore/parameters/usbfs_memory_mb'")
    print("  sudo cp 69-camrec-cameras.rules /etc/udev/rules.d/")
    print("  sudo udevadm control --reload-rules && sudo udevadm trigger")
    print("  udev rule matches Basler USB vendor id 2676 and grants the logged-in user access")
    print("  Run camrec self-check --json after reconnecting the camera")
    return 0
