"""Locating ffmpeg/ffprobe and reading their versions (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

from camrec.platform.compat import CREATE_NO_WINDOW, IS_WINDOWS


def _find_exe(name: str) -> str | None:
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
        if c.is_file():
            return str(c)
    return None


def _bundled_ffmpeg() -> str | None:
    # Portable build: ffmpeg ships inside the imageio-ffmpeg wheel. Preferred
    # over PATH so an old ffmpeg installed on a lab PC is never picked up.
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
