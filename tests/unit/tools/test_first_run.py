"""Local FFmpeg setup does not require a bundled executable."""

from __future__ import annotations

import argparse
import os
import subprocess
import zipfile
from pathlib import Path

from camrec.commands import setup_ffmpeg
from camrec.tools import first_run


def test_explicit_download_extracts_only_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(first_run, "data_dir", lambda: tmp_path / "data")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if "download" in command:
            folder = Path(command[command.index("--dest") + 1])
            wheel = folder / "imageio_ffmpeg-0.8.2-py3-none-any.whl"
            with zipfile.ZipFile(wheel, "w") as archive:
                suffix = ".exe" if os.name == "nt" else ""
                archive.writestr(f"imageio_ffmpeg/binaries/ffmpeg-test{suffix}", b"binary")
                archive.writestr("imageio_ffmpeg/binaries/README.md", b"license")
            return subprocess.CompletedProcess(command, 0, "downloaded", "")
        assert command[0].endswith(".exe") if os.name == "nt" else True
        return subprocess.CompletedProcess(command, 0, "ffmpeg version 9", "")

    monkeypatch.setattr(first_run.subprocess, "run", run)
    executable = first_run.download_ffmpeg()
    assert executable.read_bytes() == b"binary"
    assert sorted(path.name for path in executable.parent.iterdir()) == [executable.name]
    assert "--isolated" in calls[0]
    assert "--no-deps" in calls[0]


def test_setup_download_registers_executable(tmp_path, monkeypatch):
    executable = tmp_path / "ffmpeg.exe"
    executable.write_bytes(b"binary")
    monkeypatch.setattr(setup_ffmpeg, "download_ffmpeg", lambda: executable)
    monkeypatch.setattr(setup_ffmpeg, "configure_ffmpeg", lambda path: tmp_path / "ffmpeg_path.txt")
    assert setup_ffmpeg.run(argparse.Namespace(download=True, executable=None)) == 0
    assert setup_ffmpeg.run(argparse.Namespace(download=True, executable=executable)) == 2
