"""Print OS-specific setup commands; dry-run never changes the machine."""

from __future__ import annotations

import sys


def run(args) -> int:
    if args.target == "macos":
        print("macOS source installation (best effort; macOS 14+ Apple Silicon):")
        print("  git clone https://github.com/jyotirmay-neuro/camrec.git && cd camrec")
        print("  python3.12 -m venv .venv")
        print("  .venv/bin/python -m pip install '.[basler,gui]'")
        print("  .venv/bin/camrec self-check --json")
        print("  .venv/bin/camrec-gui")
        print("If the bundled ffmpeg is killed, install Homebrew ffmpeg and set IMAGEIO_FFMPEG_EXE")
        print("to its path, or check the binary with codesign. Then rerun self-check.")
        print("macOS cannot hold shutdown; keep the lid open and inspect the service statuses.")
        print("See docs/INSTALL_MACOS.md. No Mac recording or eight-hour soak has been verified.")
        return 0
    if args.target == "flir":
        print("camrec 0.1 cannot record from FLIR cameras: no FLIR/Spinnaker hardware driver is included.",
              file=sys.stderr)
        return 2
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
