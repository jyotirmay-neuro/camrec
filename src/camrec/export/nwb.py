"""NWB ImageSeries export with an external, verified video."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import imageio_ffmpeg
import numpy as np

from camrec.core.timing import metadata_csv_paths
from camrec.core.util import atomic_write_json, read_json


def frame_times_ns(root: Path) -> list[int]:
    import csv

    out = []
    for path in metadata_csv_paths(root):
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                value = row.get("frame_time_ns") or row.get("system_time_ns")
                if not value:
                    raise ValueError(f"{path}: frame has no host UTC timestamp")
                out.append(int(value))
    if not out or any(b <= a for a, b in zip(out, out[1:], strict=False)):
        raise ValueError("frame timestamps are absent or do not increase")
    return out


def _decoded_gray(video: Path, width: int, height: int) -> np.ndarray:
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    result = subprocess.run([ffmpeg, "-v", "error", "-i", str(video),
                             "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"],
                            capture_output=True, check=False)
    frame_bytes = width * height
    if result.returncode or len(result.stdout) % frame_bytes:
        raise RuntimeError(f"cannot decode {video}: {result.stderr.decode(errors='replace')[-400:]}")
    return np.frombuffer(result.stdout, dtype=np.uint8).reshape((-1, height, width))


def _archive_hevc(source: Path, destination: Path, width: int, height: int) -> float:
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [ffmpeg, "-v", "error", "-i", str(source), "-map", "0:v:0",
           "-c:v", "libx264", "-preset", "medium", "-crf", "12",
           "-pix_fmt", "yuv420p", "-color_range", "pc", "-y", str(destination)]
    result = subprocess.run(cmd, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(f"archive transcode failed: {result.stderr.decode(errors='replace')[-600:]}")
    a = _decoded_gray(source, width, height)
    b = _decoded_gray(destination, width, height)
    if a.shape != b.shape:
        raise RuntimeError("archive transcode changed the frame count or geometry")
    diff = a.astype(np.float64) - b.astype(np.float64)
    mse = np.mean(diff * diff, axis=(1, 2))
    psnr = np.where(mse == 0, 99.0, 10 * np.log10(255**2 / np.maximum(mse, 1e-12)))
    worst = float(psnr.min())
    if worst < 30:
        destination.unlink(missing_ok=True)
        raise RuntimeError(f"archive transcode failed the 30 dB frame gate ({worst:.1f} dB)")
    return worst


def export(root: str | Path, out: str | Path, *, timebase: str = "host-utc",
           archive: bool = False) -> dict:
    try:
        from pynwb import NWBHDF5IO, NWBFile
        from pynwb.file import Subject
        from pynwb.image import ImageSeries
    except ImportError as exc:
        raise RuntimeError("install camrec[nwb] to export NWB files") from exc
    root = Path(root)
    out = Path(out)
    if timebase != "host-utc":
        raise ValueError("only host-utc timebase is supported")
    summary = read_json(root / "recording_summary.json") or {}
    session = read_json(root / "session.json") or {}
    joined = summary.get("joined") or {}
    video = root / str(joined.get("file") or "")
    if not joined.get("verified") or not video.is_file():
        raise ValueError("recording has no verified joined video")
    times = frame_times_ns(root)
    expected = int((summary.get("frames") or {}).get("recorded") or 0)
    if len(times) != expected:
        raise ValueError(f"metadata has {len(times)} frames but summary reports {expected}")
    out.parent.mkdir(parents=True, exist_ok=True)
    width = int((session.get("recording") or {}).get("width") or 0)
    height = int((session.get("recording") or {}).get("height") or 0)
    codec = (session.get("recording") or {}).get("codec")
    transcoded = False
    worst_psnr = None
    if archive and codec == "H265":
        video = out.with_suffix(".mp4")
        worst_psnr = _archive_hevc(root / joined["file"], video, width, height)
        transcoded = True
    first = times[0]
    timestamps = (np.asarray(times, dtype=np.float64) - first) / 1e9
    nwb = NWBFile(
        session_description=f"camrec video recording {root.name}",
        identifier=f"camrec:{root.parent.name}:{root.name}",
        session_start_time=datetime.fromtimestamp(first / 1e9, tz=timezone.utc),
    )
    subject_id = session.get("subject_id") or summary.get("subject_id")
    if subject_id:
        nwb.subject = Subject(subject_id=str(subject_id))
    relative = Path(os.path.relpath(video, out.parent)).as_posix()
    series = ImageSeries(name="Video", external_file=[relative], starting_frame=[0],
                         format="external", timestamps=timestamps, unit="n/a",
                         dimension=[width, height],
                         description="Verified behaviour video; timestamps relative to the first host UTC frame")
    nwb.add_acquisition(series)
    with NWBHDF5IO(str(out), "w") as io:
        io.write(nwb)
    report = {"source": str(root), "nwb": str(out), "video": relative,
              "frames": len(times), "timebase": timebase, "transcoded": transcoded,
              "psnr_gate": "pass" if transcoded else "not_applicable",
              "worst_frame_psnr_db": worst_psnr}
    atomic_write_json(out.with_suffix(".export_report.json"), report)
    return report
