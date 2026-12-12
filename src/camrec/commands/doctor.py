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
        print("For FLIR, install camrec[flir] and the Spinnaker GenTL producer, then run camrec doctor flir.")
        return 0
    if args.target in ("flir", "basler-gentl"):
        import os

        from camrec.drivers.genicam import GenTLDriver, _cti_paths

        vendor = "flir" if args.target == "flir" else "basler"
        label = "FLIR" if vendor == "flir" else "Basler"
        producer = "Spinnaker" if vendor == "flir" else "Basler"
        extra = "flir" if vendor == "flir" else "gentl"
        print(f"{label} GenTL setup: use Python 3.12, install camrec[{extra}], then install the "
              f"{producer} GenTL producer.")
        paths = _cti_paths(os.environ, vendor)
        if not paths:
            print(f"{producer} GenTL producer not found. Set CAMREC_GENTL_CTI to its .cti file path.",
                  file=sys.stderr)
            return 2
        print("GenTL producers: " + ", ".join(map(str, paths)))
        try:
            cameras = GenTLDriver(vendor=vendor).enumerate()
        except Exception as exc:  # noqa: BLE001 - report SDK/driver setup errors to the user
            print(f"{label} GenTL discovery failed: {exc}", file=sys.stderr)
            return 2
        if not cameras:
            print(f"No {label} camera found. Check its viewer and camera connection.", file=sys.stderr)
            return 1
        for camera in cameras:
            print(f"Found {camera.model} serial {camera.serial} ({camera.interface})")
        return 0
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
