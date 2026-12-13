"""Locate an FFmpeg supplied by the recording computer."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from camrec.paths import data_dir

FFMPEG_WHEEL = "imageio-ffmpeg==0.8.2"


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
                      "Run camrec setup-ffmpeg --download, or install FFmpeg and run "
                      "camrec setup-ffmpeg PATH_TO_FFMPEG")


def download_ffmpeg() -> Path:
    """Download the platform wheel and install only its FFmpeg executable locally.

    The download is an explicit user action. The wheel is never added to a
    camrec distribution, and the extracted executable stays in user data.
    """
    with tempfile.TemporaryDirectory(prefix="camrec-ffmpeg-") as staging:
        folder = Path(staging)
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "--isolated", "download", "--no-deps",
             "--only-binary=:all:", "--index-url", "https://pypi.org/simple",
             "--dest", str(folder), FFMPEG_WHEEL],
            capture_output=True, text=True, timeout=180,
        )
        if proc.returncode:
            detail = (proc.stderr or proc.stdout).strip().splitlines()
            raise ValueError(f"FFmpeg download failed: {detail[-1] if detail else 'pip failed'}")
        wheels = list(folder.glob("imageio_ffmpeg-*.whl"))
        if len(wheels) != 1:
            raise ValueError("FFmpeg download did not produce exactly one wheel")
        with zipfile.ZipFile(wheels[0]) as archive:
            binaries = [name for name in archive.namelist()
                        if name.startswith("imageio_ffmpeg/binaries/ffmpeg-")
                        and name.rsplit("/", 1)[-1].startswith("ffmpeg-")]
            if len(binaries) != 1:
                raise ValueError("FFmpeg wheel has no single platform executable")
            member = binaries[0]
            target_dir = data_dir() / "ffmpeg"
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / Path(member).name
            with archive.open(member) as source, tempfile.NamedTemporaryFile(
                dir=target_dir, prefix=".ffmpeg-", suffix=".exe" if os.name == "nt" else "",
                delete=False
            ) as output:
                pending = Path(output.name)
                shutil.copyfileobj(source, output)
            try:
                if os.name != "nt":
                    pending.chmod(0o755)
                check = subprocess.run([str(pending), "-version"], capture_output=True,
                                       text=True, timeout=10)
                if check.returncode or "ffmpeg version" not in check.stdout.lower():
                    raise ValueError("Downloaded FFmpeg failed its version check")
                pending.replace(target)
            finally:
                pending.unlink(missing_ok=True)
    return target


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
