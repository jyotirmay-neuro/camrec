"""Locate an FFmpeg supplied by the recording computer."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class FFmpegPlan:
    source: str
    executable: Path | None
    instruction: str


def ffmpeg_plan() -> FFmpegPlan:
    configured = os.environ.get("IMAGEIO_FFMPEG_EXE")
    executable = configured if configured and Path(configured).is_file() else shutil.which("ffmpeg")
    if executable:
        return FFmpegPlan("system", Path(executable), "Use the installed FFmpeg executable")
    return FFmpegPlan("upstream_download", None,
                      "Install FFmpeg for this computer and run camrec setup-ffmpeg PATH_TO_FFMPEG")


def configure_ffmpeg(executable: Path) -> Path:
    """Verify a local executable and remember its path for future camrec launches."""
    executable = executable.expanduser().resolve()
    if not executable.is_file():
        raise ValueError(f"FFmpeg executable not found: {executable}")
    check = subprocess.run([str(executable), "-version"], capture_output=True, text=True, timeout=10)
    if check.returncode or "ffmpeg version" not in check.stdout.lower():
        raise ValueError(f"Not a working FFmpeg executable: {executable}")
    from camrec.paths import config_dir

    target = config_dir() / "ffmpeg_path.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(executable) + "\n", encoding="utf-8")
    os.environ["IMAGEIO_FFMPEG_EXE"] = str(executable)
    return target


def apply_ffmpeg_path() -> None:
    if "IMAGEIO_FFMPEG_EXE" in os.environ:
        return
    from camrec.paths import config_dir

    target = config_dir() / "ffmpeg_path.txt"
    if target.is_file():
        path = Path(target.read_text(encoding="utf-8").strip())
        if path.is_file():
            os.environ["IMAGEIO_FFMPEG_EXE"] = str(path)
