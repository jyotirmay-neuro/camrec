"""Frozen v5.4 golden outputs used to prove that refactors keep v5.4 behaviour (plan §12.1).

    python -m camrec.testing.legacy.golden tests/unit/golden/v54_ffv1_32x24_30f.json

re-records the golden run with v5.4 and rewrites the file. Only the columns that must stay identical across
refactors are kept; host times, folder names and other volatile fields are left out.
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

from camrec.testing.legacy.runner import run_v54
from camrec.testing.specs import FakeCameraSpec, RigSpec

GOLDEN_RIG = RigSpec(cameras=[FakeCameraSpec(serial="FAKE0001", vendor="basler", model="a2A2048-114umBAS",
                                             width=32, height=24, fps=30.0, pixel_format="Mono8", tick_hz=1e9)])
GOLDEN_SECONDS = 1.0
GOLDEN_CODEC = "FFV1"
COMPARED = ("frame_id", "block_id", "camera_timestamp_ticks", "md5", "decoded_md5", "exposure_us", "gain_db",
            "width", "height", "segment")
VOLATILE = ("received_index", "camera_timestamp_s", "frame_time_ns", "frame_time_utc", "system_time_ns",
            "system_time_utc", "host_latency_us", "monotonic_ns", "raw_byte_offset", "chunk",
            "folder name", "ffmpeg version tags")


def metadata_rows(rec: Path) -> list[dict]:
    with (rec / f"{rec.name}_metadata.csv").open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def golden_view(rec: Path) -> list[dict]:
    return [{k: row[k] for k in COMPARED} for row in metadata_rows(rec)]


def _ffmpeg_version() -> str:
    import imageio_ffmpeg
    out = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-version"], capture_output=True, text=True)
    return out.stdout.splitlines()[0] if out.stdout else "unknown"


def freeze(path: Path) -> Path:
    with tempfile.TemporaryDirectory() as tmp:
        rec = run_v54(GOLDEN_RIG, seconds=GOLDEN_SECONDS, output_dir=Path(tmp), codec=GOLDEN_CODEC)
        data = {
            "description": "v5.4 recording of the golden fake camera; compared columns only",
            "rig": GOLDEN_RIG.to_dict(), "seconds": GOLDEN_SECONDS, "codec": GOLDEN_CODEC,
            "compared_columns": list(COMPARED), "volatile_columns": list(VOLATILE),
            "made_with": {"imageio-ffmpeg": version("imageio-ffmpeg"), "ffmpeg": _ffmpeg_version()},
            "rows": golden_view(rec),
        }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
    return path


if __name__ == "__main__":
    print(freeze(Path(sys.argv[1])))
