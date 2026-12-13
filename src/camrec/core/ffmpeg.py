"""Locating ffmpeg/ffprobe and reading their versions (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from camrec.platform.compat import CREATE_NO_WINDOW, IS_WINDOWS


def _find_exe(name: str) -> str | None:
    if name == "ffprobe" and os.environ.get("IMAGEIO_FFMPEG_EXE"):
        ffmpeg = Path(os.environ["IMAGEIO_FFMPEG_EXE"])
        sibling = ffmpeg.with_name("ffprobe.exe" if IS_WINDOWS else "ffprobe")
        if sibling.is_file() and os.access(sibling, os.X_OK):
            return str(sibling)
    p = shutil.which(name)
    if p:
        return p
    # Conda puts ffmpeg in <env>\Library\bin, which is only on PATH after
    # "conda activate". Look there too so double-click launches work.
    exe = name + (".exe" if IS_WINDOWS else "")
    here = Path(__file__).resolve().parent
    for d in (Path(sys.prefix) / "Library" / "bin", Path(sys.prefix) / "Scripts",
              Path(sys.prefix) / "bin", here):
        c = d / exe
        if c.is_file() and os.access(c, os.X_OK):     # camrec: a non-executable copy is not usable
            return str(c)
    return None


def _bundled_ffmpeg() -> str | None:
    # Editable installs may have imageio's executable. The portable bundle strips
    # that binary; imageio can still resolve IMAGEIO_FFMPEG_EXE supplied by the PC.
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        return p if p and Path(p).is_file() else None
    except Exception:
        return None


def detect_ffmpeg_tools():
    ffmpeg = _bundled_ffmpeg() or _find_exe("ffmpeg")
    ffprobe = _find_exe("ffprobe")

    def version(exe):
        if not exe:
            return None
        try:
            cp = subprocess.run(
                [exe, "-version"], capture_output=True, text=True, timeout=10,
                creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0,
            )
            first = (cp.stdout or cp.stderr).splitlines()
            return first[0].strip() if first else "version unknown"
        except Exception as exc:
            return f"version check failed: {exc}"

    v = version(ffmpeg)
    vt = None
    m = re.search(r"version\s+n?(\d+)\.(\d+)", v or "")
    if m:
        vt = (int(m.group(1)), int(m.group(2)))
    return {
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "ffmpeg_version": v,
        "version_tuple": vt,
        "available": bool(ffmpeg),
    }


# ---------------------------------------------------------------------------- camrec additions


def fps_mode_args(version_tuple) -> list[str]:
    """Frame-exact passthrough for ffmpeg: `-fps_mode` from 5.1, `-vsync` before (removed in later builds)."""
    if version_tuple and tuple(version_tuple) < (5, 1):
        return ["-vsync", "passthrough"]
    return ["-fps_mode", "passthrough"]


@functools.lru_cache(maxsize=8)
def version_tuple_of(exe: str):
    """(major, minor) of an ffmpeg executable, or None."""
    try:
        cp = subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
                            creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0)
    except Exception:
        return None
    m = re.search(r"version\s+n?(\d+)\.(\d+)", cp.stdout or cp.stderr or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


@dataclass(frozen=True)
class FfmpegInfo:
    ffmpeg: str | None
    ffprobe: str | None
    version_line: str | None
    version_tuple: tuple[int, int] | None


def detect() -> FfmpegInfo:
    tools = detect_ffmpeg_tools()
    vt = tools.get("version_tuple")
    return FfmpegInfo(tools.get("ffmpeg"), tools.get("ffprobe"), tools.get("ffmpeg_version"),
                      tuple(vt) if vt else None)
