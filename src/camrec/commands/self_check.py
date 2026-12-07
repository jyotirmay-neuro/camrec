"""`camrec self-check [--json] [--cameras N]`: is this PC ready to record?

Basic checks (Phase 1 Task 6): Python, ffmpeg (found, version, can encode and decode one FFV1 frame), the
cameras the drivers see, RAM, and free space in the output folder. Per-service OS status (keep-awake,
shutdown hold, priority, RAM locking, ...) arrives with the platform services in Task 14, the capacity plan
for N cameras with the planner in Task 11.

Exit 0 when no check is `fail`, 1 otherwise.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from argparse import Namespace
from dataclasses import asdict
from pathlib import Path


def _check(name: str, state: str, detail: str) -> dict:
    return {"name": name, "state": state, "detail": detail}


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


def collect(cameras: int | None = None) -> dict:
    from camrec.core.disk import free_bytes
    from camrec.core.ffmpeg import detect_ffmpeg_tools
    from camrec.platform import services as platform_services
    from camrec.platform.compat import available_ram_bytes

    checks: list[dict] = []
    services: dict[str, dict] = {}
    v = sys.version_info
    checks.append(_check("python", "ok" if v >= (3, 10) else "fail", sys.version.split()[0]))

    tools = detect_ffmpeg_tools()
    if not tools.get("ffmpeg"):
        checks.append(_check("ffmpeg", "fail", "ffmpeg not found (install imageio-ffmpeg or put ffmpeg on PATH)"))
        services["ffmpeg"] = {"state": "unavailable", "reason": "ffmpeg not found"}
    else:
        ok, why = _ffmpeg_roundtrip(tools["ffmpeg"])
        checks.append(_check("ffmpeg", "ok" if ok else "fail", f"{tools.get('ffmpeg_version')}; {why}"))
        services["ffmpeg"] = {"state": "ok" if ok else "degraded", "reason": "" if ok else why}

    try:
        import os

        from camrec.controller.controller import enumerate_devices
        devices = enumerate_devices(dict(os.environ))
        checks.append(_check("cameras", "ok" if devices else "warn",
                             ", ".join(f"{d.vendor} {d.model} {d.serial}" for d in devices) or "no camera found"))
    except Exception as exc:  # noqa: BLE001 - a broken driver is a finding, not a crash
        checks.append(_check("cameras", "warn", f"camera drivers not available: {exc}"))

    ram = available_ram_bytes()
    checks.append(_check("ram", "ok" if (ram is None or ram > 2 * 1024 ** 3) else "warn",
                         "unknown" if ram is None else f"{ram / 1024 ** 3:.1f} GiB available"))
    try:
        free = free_bytes(Path.cwd())
        checks.append(_check("disk", "ok" if free > 20 * 1024 ** 3 else "warn",
                             f"{free / 1024 ** 3:.1f} GiB free in {Path.cwd()}"))
    except OSError as exc:
        checks.append(_check("disk", "warn", str(exc)))
    if cameras:
        checks.append(_check("capacity", "warn", f"capacity plan for {cameras} camera(s) arrives in Task 11"))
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
    return 1 if any(c["state"] == "fail" for c in data["checks"]) else 0
