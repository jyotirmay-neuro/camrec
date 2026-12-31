"""Check Python, FFmpeg, camera drivers, visible cameras, memory, disk and platform services.

Every check that is not OK carries a `fix`: the exact steps or command for this installation. The disk
check uses the recording folder (Documents/Camrec unless the user chose another one). The GUI's
"Check & fix" tab shows the same checks. Exit 0 when no check fails.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from argparse import Namespace
from dataclasses import asdict
from pathlib import Path

from camrec import vendors

ESSENTIAL = ("python", "ffmpeg", "basler_driver", "flir_driver", "cameras", "ram", "disk", "unfinished")


def _check(name: str, state: str, detail: str, fix: str = "") -> dict:
    return {"name": name, "state": state, "detail": detail, "fix": fix,
            "essential": name in ESSENTIAL}


def _driver_checks(env) -> list[dict]:
    """One check per camera vendor: is its SDK route usable, and what exactly to do if not."""
    from camrec.drivers import base, get_driver
    from camrec.install_help import basler_fix, flir_fix, piopsin_fix

    out = []
    for vendor, label, fix in (("basler", "Basler", basler_fix), ("flir", "Teledyne FLIR", flir_fix),
                               ("piopsin", "PiOpsin", piopsin_fix)):
        try:
            found = get_driver(vendor, env).enumerate()
        except (ImportError, NotImplementedError, base.DriverError) as exc:
            out.append(_check(f"{vendor}_driver", "warn", f"{label} support is not ready: {exc}",
                              fix(str(exc).split(". ")[0]).text()))
            continue
        except Exception as exc:  # noqa: BLE001 - a broken SDK is a finding, not a crash
            out.append(_check(f"{vendor}_driver", "warn", f"{label} SDK failed while looking for cameras: {exc}",
                              f"Reconnect the camera, close other camera programs (e.g. {label} viewer) "
                              "and run the check again. If it persists, reinstall the vendor SDK."))
            continue
        out.append(_check(f"{vendor}_driver", "ok", f"{label} support installed; {len(found)} camera(s) visible"))
    return out


def _ffmpeg_failure(returncode: int, stderr: str, executable: str, platform: str | None = None) -> str:
    detail = (stderr or "").strip()[-200:]
    if (platform or sys.platform) == "darwin" and returncode == -9:
        return (f"ffmpeg was killed (SIGKILL): {executable}. A macOS signature issue is possible; "
                "run camrec doctor macos and try Homebrew ffmpeg via IMAGEIO_FFMPEG_EXE")
    return f"ffmpeg exit {returncode}: {detail or 'no error text'}"


def _ffmpeg_roundtrip(ffmpeg: str) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as td:
        raw = Path(td) / "f.raw"
        raw.write_bytes(bytes(range(256)) * 12)          # one 64x48 Mono8 frame
        mkv = Path(td) / "f.mkv"
        try:
            enc = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-f", "rawvideo",
                                  "-pix_fmt", "gray", "-video_size", "64x48", "-i", str(raw), "-c:v", "ffv1",
                                  str(mkv)], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"FFV1 encode could not run: {exc}; run camrec doctor macos on a Mac"
        if enc.returncode or not mkv.exists():
            return False, f"FFV1 encode failed: {_ffmpeg_failure(enc.returncode, enc.stderr, ffmpeg)}"
        try:
            dec = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(mkv), "-f",
                                  "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"FFV1 decode could not run: {exc}; run camrec doctor macos on a Mac"
        if dec.returncode:
            return False, f"FFV1 decode failed: {_ffmpeg_failure(dec.returncode, dec.stderr.decode(errors='replace'), ffmpeg)}"
        if dec.stdout != raw.read_bytes():
            return False, "FFV1 round trip did not return the same pixels"
    return True, "FFV1 encode + decode round trip is bit-exact"


def collect(cameras: int | None = None, output_dir: Path | None = None, env: dict | None = None) -> dict:
    from camrec.core.disk import free_bytes
    from camrec.core.ffmpeg import detect_ffmpeg_tools
    from camrec.platform import services as platform_services
    from camrec.platform.compat import available_ram_bytes

    checks: list[dict] = []
    services: dict[str, dict] = {}
    v = sys.version_info
    checks.append(_check("python", "ok" if v >= (3, 10) else "fail", sys.version.split()[0]))

    import os

    from camrec.install_help import ffmpeg_fix

    tools = detect_ffmpeg_tools()
    if not tools.get("ffmpeg"):
        checks.append(_check("ffmpeg", "fail", "FFmpeg not found: camrec cannot encode or verify video",
                             ffmpeg_fix().text()))
        services["ffmpeg"] = {"state": "unavailable", "reason": "ffmpeg not found"}
    else:
        ok, why = _ffmpeg_roundtrip(tools["ffmpeg"])
        checks.append(_check("ffmpeg", "ok" if ok else "fail", f"{tools.get('ffmpeg_version')}; {why}",
                             "" if ok else "This FFmpeg does not work. " + ffmpeg_fix().text()))
        services["ffmpeg"] = {"state": "ok" if ok else "degraded", "reason": "" if ok else why}

    env = dict(os.environ if env is None else env)
    devices = []
    try:
        from camrec.controller.controller import enumerate_devices
        devices = enumerate_devices(env)
    except Exception:  # noqa: BLE001 - reported by the camera check below
        pass
    if not env.get("CAMREC_FAKE_RIG"):
        drivers = _driver_checks(env)
        vendors_with_cameras = {d.vendor for d in devices}
        for check in drivers:
            vendor = check["name"].removesuffix("_driver")
            if check["state"] != "ok" and vendors_with_cameras and vendor not in vendors_with_cameras:
                # Another maker's cameras work: this SDK is only needed for its own cameras.
                check["state"] = "ok"
                check["detail"] = f"not installed; only needed for {vendors.label(vendor)} cameras"
        checks += drivers
    try:
        from camrec.controller.controller import enumerate_devices
        devices = devices or enumerate_devices(env)
        checks.append(_check("cameras", "ok" if devices else "warn",
                             ", ".join(f"{d.vendor} {d.model} {d.serial}" for d in devices) or "no camera found",
                             "" if devices else
                             "1. Fix any camera-driver item above first. 2. Plug the camera into a USB 3 port "
                             "(blue or marked SS) with its own cable, not through a hub. 3. Close the vendor "
                             "viewer (pylon Viewer / SpinView): only one program can use a camera. "
                             "4. Click 'Find cameras' in camrec, or run this check again."))
    except Exception as exc:  # noqa: BLE001 - a broken driver is a finding, not a crash
        checks.append(_check("cameras", "warn", f"camera drivers not available: {exc}"))

    ram = available_ram_bytes()
    low_ram = ram is not None and ram <= 2 * 1024 ** 3
    checks.append(_check("ram", "warn" if low_ram else "ok",
                         "unknown" if ram is None else f"{ram / 1024 ** 3:.1f} GiB available",
                         "Close other programs (browsers, video players) before recording." if low_ram else ""))
    if output_dir is None:
        from camrec.controller.controller import saved_output_dir
        output_dir = saved_output_dir()
    probe = Path(output_dir)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        free = free_bytes(probe)
        low = free <= 20 * 1024 ** 3
        checks.append(_check("disk", "warn" if low else "ok",
                             f"{free / 1024 ** 3:.1f} GiB free for recordings in {output_dir}",
                             "Free up space on that drive, or choose another recording folder "
                             "(Record tab → 'Change…')." if low else ""))
    except OSError as exc:
        checks.append(_check("disk", "warn", str(exc)))
    from camrec.controller.controller import is_cloud_synced
    if is_cloud_synced(output_dir):
        checks.append(_check("disk", "warn",
                             f"The recording folder {output_dir} is inside a cloud-synced folder",
                             "Cloud sync can upload or move large RAW files away while camrec still needs them. "
                             "Choose a local folder that is not synced (Record tab → 'Change...'), "
                             "for example C:\\Camrec or D:\\Camrec."))
    try:
        from camrec.controller.recovery import unfinished
        pending = unfinished(output_dir)
    except Exception:  # noqa: BLE001 - a scan problem is not a recorder failure
        pending = []
    from camrec.install_help import camrec_command
    checks.append(_check("unfinished", "warn" if pending else "ok",
                         f"{len(pending)} recording(s) still have RAW data to encode" if pending
                         else "no unfinished recordings",
                         ("Open camrec's 'Recordings' tab and click 'Finish (recover) all', or run: "
                          + camrec_command("recover", str(output_dir))) if pending else ""))
    if cameras:
        checks.append(_check("capacity", "warn", f"capacity for {cameras} camera(s) depends on their settings; "
                             "make a trial recording at the intended resolution and frame rate"))
    for name, status in platform_services().items():
        services[name] = asdict(status)
        checks.append(_check(name, "ok" if status.state == "ok" else "warn", status.reason or "available"))
    if sys.platform.startswith("linux"):
        path = Path("/sys/module/usbcore/parameters/usbfs_memory_mb")
        try:
            limit = int(path.read_text(encoding="ascii").strip())
            checks.append(_check("usbfs_memory", "ok" if limit >= 1000 else "warn",
                                 f"usbfs_memory_mb={limit}; use at least 1000 for multiple Basler cameras"))
        except (OSError, ValueError):
            checks.append(_check("usbfs_memory", "warn", "usbfs_memory_mb could not be read"))
    return {"checks": checks, "services": services}


def run(args: Namespace) -> int:
    data = collect(args.cameras)
    if args.json:
        print(json.dumps(data, indent=1))
    else:
        for c in data["checks"]:
            print(f"[{c['state'].upper():4}] {c['name']}: {c['detail']}")
            if c.get("fix") and c.get("essential"):
                for i, line in enumerate(c["fix"].splitlines()):
                    print(("       HOW TO FIX: " if i == 0 else "                   ") + line.strip())
    return 1 if any(c["state"] == "fail" for c in data["checks"]) else 0
