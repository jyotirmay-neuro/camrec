"""`camrec doctor TARGET`: check one camera route or tool and print the exact steps to fix it.

The GUI's "Check & fix" tab runs the same checks through `diagnose()` and shows the output in its window.
Nothing here changes the machine; `--dry-run` is accepted for compatibility.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable

TARGETS = ("basler", "flir", "basler-gentl", "piopsin", "ffmpeg", "linux", "macos")

Writer = Callable[[str], None]


def _macos(out: Writer, err: Writer) -> int:
    out("macOS source installation (best effort; macOS 14+ Apple Silicon):")
    out("  git clone https://github.com/jyotirmay-neuro/camrec.git && cd camrec")
    out("  python3.12 -m venv .venv")
    out("  .venv/bin/python -m pip install '.[basler,gui]'")
    out("  .venv/bin/camrec self-check --json")
    out("  .venv/bin/camrec-gui")
    out("If the bundled ffmpeg is killed, install Homebrew ffmpeg and set IMAGEIO_FFMPEG_EXE")
    out("to its path, or check the binary with codesign. Then rerun self-check.")
    out("macOS cannot hold shutdown; keep the lid open and inspect the service statuses.")
    out("See docs/INSTALL_MACOS.md. No Mac recording or eight-hour soak has been verified.")
    out("For FLIR, install camrec[flir] and the Spinnaker GenTL producer, then run camrec doctor flir.")
    return 0


def _gentl(vendor: str, out: Writer, err: Writer) -> int:
    from camrec.drivers.genicam import GenTLDriver, _cti_paths
    from camrec.install_help import FLIR_PACKAGES, camrec_command, pip_install_command

    label = "FLIR" if vendor == "flir" else "Basler"
    producer = "Spinnaker" if vendor == "flir" else "Basler"
    extra = "flir" if vendor == "flir" else "gentl"
    out(f"{label} GenTL setup: use Python 3.12, install camrec[{extra}], then install the "
        f"{producer} GenTL producer.")
    out(f"  Python bridge for this installation: {pip_install_command(FLIR_PACKAGES)}")
    paths = _cti_paths(os.environ, vendor)
    if not paths:
        err(f"{producer} GenTL producer not found. Set CAMREC_GENTL_CTI to its .cti file path.")
        err(f"  1. Install the {producer} SDK from the camera maker (it contains the GenTL producer, a .cti file).")
        err("  2. In camrec open 'Check & fix' and click 'Choose FLIR GenTL producer...', or set "
            "CAMREC_GENTL_CTI to the .cti file's full path.")
        err(f"  3. Run again: {camrec_command('doctor', 'flir' if vendor == 'flir' else 'basler-gentl')}")
        return 2
    out("GenTL producers: " + ", ".join(map(str, paths)))
    try:
        cameras = GenTLDriver(vendor=vendor).enumerate()
    except Exception as exc:  # noqa: BLE001 - report SDK/driver setup errors to the user
        err(f"{label} GenTL discovery failed: {exc}")
        return 2
    if not cameras:
        err(f"No {label} camera found. Check its viewer and camera connection.")
        err("  Close SpinView or any other camera program, reconnect the USB cable to a USB 3 port, "
            "then run this check again.")
        return 1
    for camera in cameras:
        out(f"Found {camera.model} serial {camera.serial} ({camera.interface})")
    return 0


def _basler(out: Writer, err: Writer) -> int:
    from camrec.drivers import base
    from camrec.drivers.basler import BaslerDriver
    from camrec.install_help import BASLER_PACKAGES, pip_install_command

    out("Basler (pylon) camera check")
    try:
        cameras = BaslerDriver().enumerate()
    except (ImportError, base.DriverError) as exc:
        err(f"Basler support is not ready: {exc}")
        err(f"  Install it: {pip_install_command(BASLER_PACKAGES)}")
        err("  Or click 'Install Basler support' in camrec's 'Check & fix' tab, then restart camrec.")
        return 2
    except Exception as exc:  # noqa: BLE001 - an SDK failure is reported, not raised
        err(f"Basler SDK failed while looking for cameras: {exc}")
        return 2
    out("  pypylon is installed and working.")
    if not cameras:
        err("No Basler camera found.")
        err("  1. Plug the camera into a USB 3 port (blue or marked SS), directly, not through a hub.")
        err("  2. Close pylon Viewer or any other program that may be using the camera.")
        if sys.platform == "win32":
            err("  3. If Windows lists the camera as an unknown device, install Basler's 'pylon Camera "
                "Software Suite' from baslerweb.com: it contains the USB3 camera driver.")
        elif sys.platform.startswith("linux"):
            err("  3. On Linux, give your user access to the camera: run 'camrec doctor linux' and "
                "follow its steps.")
        err("  Then click 'Find cameras' in camrec or run this check again.")
        return 1
    for camera in cameras:
        out(f"Found {camera.model} serial {camera.serial} ({camera.interface})")
    return 0


def _piopsin(out: Writer, err: Writer) -> int:
    from camrec.drivers import base, piopsin
    from camrec.install_help import piopsin_fix

    out("PiOpsin network camera check")
    try:
        driver = piopsin.PiopsinDriver()
    except ImportError as exc:
        err(piopsin_fix(str(exc)).text())
        return 2
    cameras = driver.enumerate()
    if not cameras:
        err("No PiOpsin camera answered on this computer's networks.")
        err("  1. Wait until the camera's light is steady after switching it on.")
        err("  2. Check its network cable. It works on the same network as this computer or plugged directly into it.")
        err("  3. If a firewall asks about camrec, allow private networks.")
        err("  4. For a camera behind a router, enter its address: 'Camera addresses...' in 'Check & fix', or "
            f"set {piopsin.HOSTS_VAR}.")
        return 1
    result = 0
    for info in cameras:
        out(f"Found {info.model} serial {info.serial}" + (f" ({info.user_id})" if info.user_id else ""))
        try:
            handle = driver.open(info.serial)
        except base.DriverError as exc:
            err(f"  It cannot be opened: {exc}")
            result = 2
            continue
        try:
            speed = handle.link_bytes_s()
            out(f"  Network: {speed / 1e6:.0f} MB/s" if speed else "  Network speed not measured (camera is busy)")
            status = handle.camera_status()
            for warning in status.get("warnings") or []:
                err(f"  Camera reports: {warning}")
                result = max(result, 1)
            for kept in status.get("retained") or []:
                err(f"  It holds {kept['records']} records of an interrupted recording ({kept['bytes'] / 1e6:.0f} MB). "
                    f"Get them with: piopsin fetch {info.serial}")
                result = max(result, 1)
        finally:
            handle.close()
    return result


def _ffmpeg(out: Writer, err: Writer) -> int:
    from camrec.commands.self_check import _ffmpeg_roundtrip
    from camrec.core.ffmpeg import detect_ffmpeg_tools
    from camrec.install_help import ffmpeg_fix

    tools = detect_ffmpeg_tools()
    if not tools.get("ffmpeg"):
        err(ffmpeg_fix().text())
        return 2
    out(f"FFmpeg: {tools['ffmpeg']}")
    out(f"  {tools.get('ffmpeg_version')}")
    ok, why = _ffmpeg_roundtrip(tools["ffmpeg"])
    (out if ok else err)(f"  Video test: {why}")
    if not ok:
        err("This FFmpeg does not work. " + ffmpeg_fix().text())
    return 0 if ok else 2


def _linux(out: Writer, err: Writer) -> int:
    out("Linux Basler setup (inspect before running):")
    out("  sudo sh -c 'echo 1000 > /sys/module/usbcore/parameters/usbfs_memory_mb'")
    out("  sudo cp 69-camrec-cameras.rules /etc/udev/rules.d/")
    out("  sudo udevadm control --reload-rules && sudo udevadm trigger")
    out("  udev rule matches Basler USB vendor id 2676 and grants the logged-in user access")
    out("  Run camrec self-check --json after reconnecting the camera")
    try:
        from importlib.resources import files
        rule = files("camrec.resources") / "udev" / "69-camrec-cameras.rules"
        out(f"  The rules file is at: {rule}")
    except Exception:  # noqa: BLE001 - the path is a convenience only
        pass
    return 0


def diagnose(target: str, out: Writer, err: Writer | None = None) -> int:
    """Run one doctor target, sending its lines to `out` (and problems to `err`)."""
    err = err or out
    if target == "macos":
        return _macos(out, err)
    if target in ("flir", "basler-gentl"):
        return _gentl("flir" if target == "flir" else "basler", out, err)
    if target == "basler":
        return _basler(out, err)
    if target == "piopsin":
        return _piopsin(out, err)
    if target == "ffmpeg":
        return _ffmpeg(out, err)
    if target == "linux":
        return _linux(out, err)
    err(f"camrec doctor {target}: no automated setup; run camrec self-check")
    return 2


def run(args) -> int:
    return diagnose(args.target, out=print, err=lambda line: print(line, file=sys.stderr))
