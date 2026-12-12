"""Finding unfinished RAW chunks and unjoined recordings (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import csv
import re
from pathlib import Path

from camrec.core.config import ACTIVE_MARKER, CODECS, DEFAULT_FPS, JOIN_MARK, STAGING_DIRNAME
from camrec.core.encoders import video_settings
from camrec.core.jobs import ChunkJob
from camrec.core.util import read_json


def find_pending_raw_chunks(folder: Path, exclude_dirs=()) -> list[Path]:
    """RAW chunks never verified. Accepts an output folder, a recording
    folder or a raw_staging folder; also finds v4.0 leftovers."""
    folder = Path(folder)
    found = set()
    for pat in ("chunk_*.raw", f"{STAGING_DIRNAME}/chunk_*.raw",
                f"*/{STAGING_DIRNAME}/chunk_*.raw", "*/chunk_*.raw"):
        for p in folder.glob(pat):
            if p.is_file():
                found.add(p.resolve())
    excl = {Path(d).resolve() for d in exclude_dirs}
    return sorted(p for p in found if p.parent not in excl)


def job_from_staged_raw(raw_path: Path) -> ChunkJob:
    raw_path = Path(raw_path)
    staging = raw_path.parent
    stem = raw_path.stem
    final = staging.parent if staging.name == STAGING_DIRNAME else staging

    w = h = fps = None
    pixel_format = "Mono8"
    codec = preset = crf = encoder = None
    info = read_json(staging / f"{stem}_info.json") or read_json(final / f"{stem}_info.json")
    if info:
        ch = info.get("chunk", {}) or {}
        w = ch.get("width") or info.get("Width")          # v5 / v4 layouts
        h = ch.get("height") or info.get("Height")
        fps = ch.get("fps") or info.get("AcquisitionFrameRate")
        pixel_format = ch.get("pixel_format") or "Mono8"
        codec, preset, crf, encoder = ch.get("codec"), ch.get("preset"), ch.get("crf"), ch.get("encoder")
    sess = read_json(final / "session.json") or {}
    if codec is None:
        rec = sess.get("recording") or {}
        codec, preset, crf, encoder = rec.get("codec"), rec.get("preset"), rec.get("crf"), rec.get("encoder")
    codec, preset, crf, encoder = video_settings(codec, preset, crf, encoder)

    if not (w and h):
        for cp in (staging / f"{stem}_metadata.csv", final / f"{stem}_metadata.csv"):
            if not cp.exists():
                continue
            try:
                with open(cp, newline="", encoding="utf-8", errors="replace") as f:
                    r = csv.DictReader(f)
                    row = next(r, None)
                if row and row.get("width") and row.get("height"):
                    w, h = int(row["width"]), int(row["height"])
                    break
            except Exception:
                pass

    if not (w and h):
        raise RuntimeError(f"{raw_path.name}: cannot determine frame size (no info JSON or CSV).")

    if not fps:
        fps = (sess.get("settings") or {}).get("fps") or DEFAULT_FPS

    return ChunkJob(
        raw_path=raw_path, staging_dir=staging, final_dir=final, stem=stem,
        width=int(w), height=int(h), fps=float(fps), frame_count=None, recovery=True,
        codec=codec, preset=preset, crf=crf, encoder=encoder, pixel_format=pixel_format,
    )


def load_csv_md5s(paths) -> dict[int, str]:
    for p in paths:
        p = Path(p)
        if not p.exists():
            continue
        out = {}
        try:
            with open(p, newline="", encoding="utf-8", errors="replace") as f:
                r = csv.reader(f)
                header = next(r, None)
                if not header or "md5" not in header or "chunk_frame_index" not in header:
                    return {}
                i_idx = header.index("chunk_frame_index")
                i_md5 = header.index("md5")
                for row in r:
                    try:
                        m = row[i_md5]
                        if len(m) == 32:
                            out[int(row[i_idx])] = m
                    except (IndexError, ValueError):
                        continue    # torn last line after a crash
        except Exception:
            return {}
        return out
    return {}


# ---------------------------------------------------------------------------
# Joining the chunks of a finished recording into one file
# ---------------------------------------------------------------------------

def joined_path(root: Path, codec: str, mixed: bool = False) -> Path:
    tag = "_MIXED-ENCODERS" if mixed else ""
    return Path(root) / f"{Path(root).name}{tag}{CODECS[codec]['joined_ext']}"


def chunk_stems(root: Path) -> list[str]:
    """Every chunk this recording ever had: info JSONs, RAWs, MKVs."""
    root = Path(root)
    stems = set()
    for d in (root, root / STAGING_DIRNAME):
        for p in d.glob("chunk_*_info.json"):
            stems.add(p.name[: -len("_info.json")])
        for p in d.glob("chunk_*.raw"):
            stems.add(p.stem)
    for p in root.glob("chunk_*.mkv"):
        stems.add(p.stem)
    return sorted(stems)


def join_precheck(root: Path) -> tuple[bool, str]:
    """Cheap test: should this recording be joined (or its join finished) now?"""
    root = Path(root)
    sess = read_json(root / "session.json") or {}
    if not (sess.get("recording") or {}).get(JOIN_MARK):
        return False, "recorded before v5.3 (never joined automatically)"
    staging = root / STAGING_DIRNAME
    if (staging / ACTIVE_MARKER).exists():
        return False, "recording active"
    # No summary but no active marker either: the program ended without
    # writing one (power cut / killed); the recovery removed the marker.
    summary = read_json(root / "recording_summary.json") or {}
    joined = summary.get("joined") or {}
    if joined.get("file"):
        left = [s for s in joined.get("chunks", []) if (root / f"{s}.mkv").exists()]
        return (True, "clean-up") if left else (False, "already joined")
    if any(staging.glob("chunk_*.raw")):
        return False, "chunks still waiting to be encoded and verified"
    if not any(root.glob("chunk_*.mkv")):
        return False, "no chunk videos"
    return True, ""


def find_unjoined_sessions(folder: Path) -> list[Path]:
    """Finished v5.3+ recordings in FOLDER (or FOLDER itself) not joined yet."""
    folder = Path(folder)
    out = []
    for d in [folder, *(p for p in folder.iterdir() if p.is_dir())] if folder.is_dir() else []:
        if (d / "session.json").exists() and join_precheck(d)[0]:
            out.append(d)
    return out


def parse_framemd5(path: Path) -> tuple[list[str], str, list[int], int]:
    """(packet hashes, extradata hash, pts, timebase denominator) of stream 0
    from an ffmpeg framemd5 file written with -c copy (= hashes of the stored
    packets).

    The timebase matters: pts are in container ticks, and what that tick is
    worth differs per format (Matroska quantises to 1 ms whatever is asked of
    it, MP4 takes the timescale it is given). Frame times are only ever
    checked against a tick computed in the timebase that comes back here."""
    hashes, pts, extradata, tb = [], [], "", 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if line.startswith("#"):
                # "#extradata 0,    2437, 632c7ea3..." (size, md5 of the codec header)
                if re.match(r"#extradata 0[,:]", line):
                    extradata = line.split(",")[-1].strip()
                # "#tb 0: 1/1000"
                m = re.match(r"#tb 0:\s*(\d+)/(\d+)", line)
                if m and int(m.group(1)) == 1:
                    tb = int(m.group(2))
                continue
            parts = [x.strip() for x in line.split(",")]
            if len(parts) < 6 or parts[0] != "0":
                continue
            pts.append(int(parts[2]))
            hashes.append(parts[5])
    return hashes, extradata, pts, tb
