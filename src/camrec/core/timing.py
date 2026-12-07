"""Frame-timing analysis, timing reports and Matroska v2 timestamp files (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import array
import csv
import os
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from camrec.core.config import APP_NAME, DEFAULT_FPS, REAL_TIMESTAMPS_FILE, STAGING_DIRNAME
from camrec.core.log import log
from camrec.core.schemas import stamp
from camrec.core.util import atomic_write_json, read_json, utc_iso_ns

# ---------------------------------------------------------------------------
# Frame timing: what the CAMERA says about when each frame was taken
#
# Windows is not a real-time OS: under load the moment the host SEES a frame
# moves by 3-50 ms, and so does anything timed by the host clock. None of that
# touches the numbers used here. The camera latches its own hardware timestamp
# at exposure start and ships it with the frame (ChunkTimestamp, 1 tick = 1 ns
# on this USB3 Vision camera), so:
#   - INTERVALS between frames are camera-accurate, whatever the PC is doing
#   - absolute wall-clock position comes from one anchor per segment (see
#     CSV_HEADER), so it carries the host clock's one-off error at the anchor
#     frame only, and does not accumulate
#   - dropped frames are counted from the camera's FrameID, not guessed from
#     timing
#
# FUTURE (not implemented, deliberately): synchronising the camera clock with
# other devices in the rig - DAQ, stimulus, TTL, a second camera. The camera
# crystal and the DAQ crystal drift apart by tens of ppm, so the mapping above
# is only good inside this one camera's world. The intended route, when the
# rig needs it, is HARDWARE and needs no software clock tricks:
#   1. Camera Line out set to ExposureActive (one pulse per exposure). Wire it
#      to a spare DAQ input and record it with the behaviour/ephys data. Every
#      pulse is one row of the metadata CSV, in order, so the two data sets
#      align exactly with no clock fitting at all.
#   2. Or run the camera as trigger slave (TriggerMode On, TriggerSource
#      Line1) from the rig's master clock: then the camera cannot drift from
#      the rig by construction, and the frame rate is whatever the master says.
#   3. Only if neither is wired: fit camera_timestamp_s against the other
#      device's clock (linear, 2 parameters) over the whole session and store
#      the fit. Software-only, and the weakest of the three.
# Whichever is chosen, the per-frame camera timestamps recorded now are what
# makes it possible later; nothing has to be re-recorded.
# ---------------------------------------------------------------------------

TIMEBASE_HZ = 1_000_000          # video container ticks per second (1 us)
CFR_TOLERANCE_FRACTION = 0.25    # |dt - period| above this x period = not CFR
DRIFT_WARN_PPM = 200.0           # camera vs host clock; above this, say so


def _num(v, cast=float):
    try:
        if v is None or v == "":
            return None
        return cast(v)
    except (TypeError, ValueError):
        return None


def metadata_csv_paths(root: Path) -> list[Path]:
    """The metadata CSV(s) of a recording: the merged one written by the join
    if it exists, else every chunk CSV in order (also inside raw_staging, so a
    recording that was never joined can still be analysed)."""
    root = Path(root)
    merged = root / f"{root.name}_metadata.csv"
    if merged.exists():
        return [merged]
    out = sorted(root.glob("chunk_*_metadata.csv"))
    out += sorted((root / STAGING_DIRNAME).glob("chunk_*_metadata.csv"))
    return out


def read_frame_table(paths) -> dict:
    """Per-frame timing of a whole recording, in capture order, as compact
    columns (array.array, 8 bytes per value). A column-per-field table instead
    of a row of objects per frame because an 8 h recording is ~900,000 frames:
    as dicts that is hundreds of MB, and this runs while ffmpeg is joining.

    Missing values: frame_id/ticks = -1, times = 0 (no frame is at epoch 0).
    Torn last lines (crash, power cut) are skipped, never guessed."""
    cols = {k: array.array("q") for k in ("frame_id", "pulse_index", "ticks", "frame_ns", "system_ns", "segment",
                                         "chunk_index")}
    cols["latency_us"] = array.array("d")
    chunks: list[str] = []
    for p in paths:
        p = Path(p)
        if not p.exists():
            continue
        stem_from_file = p.name.replace("_metadata.csv", "")
        with open(p, newline="", encoding="utf-8", errors="replace") as f:
            r = csv.reader(f)
            header = next(r, None) or []
            if "chunk_frame_index" not in header:
                continue
            ix = {name: header.index(name) for name in
                  ("frame_id", "camera_timestamp_ticks", "frame_time_ns", "system_time_ns",
                   "host_latency_us", "segment", "chunk", "pulse_index") if name in header}

            def get(row, name, cast=int, default=-1):
                i = ix.get(name)  # noqa: B023 - defined and used in the same iteration
                if i is None:
                    return default
                v = _num(row[i], cast)
                return default if v is None else v

            for row in r:
                if len(row) != len(header):
                    continue
                stem = row[ix["chunk"]] if "chunk" in ix else stem_from_file
                if not chunks or chunks[-1] != stem:
                    chunks.append(stem)
                cols["chunk_index"].append(len(chunks) - 1)
                cols["frame_id"].append(get(row, "frame_id"))
                cols["pulse_index"].append(get(row, "pulse_index"))
                cols["ticks"].append(get(row, "camera_timestamp_ticks"))
                cols["frame_ns"].append(get(row, "frame_time_ns", default=0))
                cols["system_ns"].append(get(row, "system_time_ns", default=0))
                cols["segment"].append(get(row, "segment", default=0))
                cols["latency_us"].append(get(row, "host_latency_us", float, float("nan")))
    out = {k: np.frombuffer(v, dtype=np.int64 if v.typecode == "q" else np.float64)
           for k, v in cols.items()}
    out["chunks"] = chunks
    out["n"] = len(out["frame_id"])
    return out


def analyse_frame_timing(tab: dict, nominal_fps: float) -> dict:
    """Capture drift, jitter and frame drops of one recording, from the
    camera's own clock. Pure analysis: reads nothing, writes nothing."""
    n = tab["n"]
    out: dict = {
        "frames_in_metadata": n,
        "nominal_fps": nominal_fps,
        "time_source": "none",
        "segments": [],
        "gaps": [],
        "frames_missing": 0,
        "measured_fps": None,
        "drift_vs_nominal_ppm": None,
        "host_clock_drift_ppm": None,
        "cfr_ok": None,
        "problems": [],
    }
    if not n:
        out["problems"].append("no per-frame metadata found")
        return out

    cam_ns = tab["frame_ns"]
    have_cam = int(np.count_nonzero(cam_ns > 0))
    if have_cam == n:
        out["time_source"] = "camera hardware timestamp"
    elif have_cam:
        out["time_source"] = f"camera hardware timestamp ({have_cam}/{n} frames)"
        out["problems"].append(f"{n - have_cam} frame(s) carry no camera timestamp")
    else:
        out["time_source"] = "HOST CLOCK ONLY (no camera timestamp in the metadata)"
        out["problems"].append(
            "no camera timestamps: frame times are host timestamps and jitter with system load")

    # The time of each frame: camera clock where there is one, host clock only
    # as a last resort, so a recording made without chunk mode still reports.
    t_all = np.where(cam_ns > 0, cam_ns, tab["system_ns"]).astype(np.float64)

    fid = tab["frame_id"]
    pulse = tab.get("pulse_index")
    have_pulse = pulse is not None and bool(np.any(pulse >= 0))

    # One segment = one stretch over which the camera's tick counter ran
    # without a reset (a USB reconnect restarts it, and the frame times are
    # re-anchored to the host clock there). FrameID restarts with it, so BOTH
    # the frame-drop count and the measured rate are computed per segment: a
    # reconnect is a break in the recording, not 7,000 dropped frames.
    span_ns_total = 0.0
    steps_total = 0
    all_dt: list[np.ndarray] = []
    pulse_periods: list[np.ndarray] = []
    pulse_gaps = 0
    for seg in np.unique(tab["segment"]):
        where = np.nonzero(tab["segment"] == seg)[0]
        m = tab["segment"] == seg
        t = t_all[m]
        t = t[t > 0]
        info = {"segment": int(seg), "frames": int(len(where))}

        # Frames the camera acquired but the PC never got: FrameID counts them,
        # whatever the cause (dropped in the camera, lost on the USB link).
        kn = where[fid[where] >= 0]
        if len(kn) >= 2:
            f = fid[kn]
            step = np.diff(f)
            bad = np.nonzero(step > 1)[0]
            missing = int(step[step > 1].sum() - len(bad))
            info["frames_missing"] = missing
            out["frames_missing"] += missing
            for k in bad:
                if len(out["gaps"]) >= 1000:
                    break
                j = int(kn[k + 1])
                out["gaps"].append({
                    "segment": int(seg),
                    "after_frame_id": int(f[k]), "next_frame_id": int(f[k + 1]),
                    "missing": int(step[k] - 1),
                    "chunk": tab["chunks"][int(tab["chunk_index"][j])] if tab["chunks"] else "",
                    "utc": utc_iso_ns(int(t_all[j])) if t_all[j] > 0 else None,
                })

        if have_pulse:
            p = pulse[where]
            good = p >= 0
            if np.count_nonzero(good) >= 2:
                psteps = np.diff(p[good])
                pg = int(np.maximum(psteps - 1, 0).sum())
                pulse_gaps += pg
                info["missed_triggers"] = pg
                pt = t_all[where][good]
                pulse_periods.append(np.diff(pt)[psteps == 1])

        if len(t) >= 2:
            dt = np.diff(t)
            all_dt.append(dt)
            sf = fid[m]
            sf = sf[sf >= 0]
            # Steps of the CAMERA, not of the file: a dropped frame still
            # advanced the camera by one period, so counting FrameID steps is
            # what makes measured_fps immune to drops.
            steps = int(sf[-1] - sf[0]) if len(sf) >= 2 else (len(t) - 1)
            span = float(t[-1] - t[0])
            if steps > 0 and span > 0:
                span_ns_total += span
                steps_total += steps
                info["measured_fps"] = steps / (span / 1e9)
            info.update({
                "duration_s": span / 1e9,
                "first_utc": utc_iso_ns(int(t[0])),
                "last_utc": utc_iso_ns(int(t[-1])),
                "dt_ms_min": float(dt.min()) / 1e6,
                "dt_ms_max": float(dt.max()) / 1e6,
                "dt_ms_median": float(np.median(dt)) / 1e6,
                "dt_ms_sd": float(dt.std()) / 1e6,
            })
        out["segments"].append(info)

    if steps_total > 0 and span_ns_total > 0:
        measured = steps_total / (span_ns_total / 1e9)
        out["measured_fps"] = measured
        if nominal_fps > 0:
            out["drift_vs_nominal_ppm"] = (measured / nominal_fps - 1.0) * 1e6
            out["seconds_lost_per_hour_vs_nominal"] = (1.0 - nominal_fps / measured) * 3600.0

    if have_pulse:
        out["frames_missing"] = max(out["frames_missing"], pulse_gaps)
        periods = np.concatenate([v for v in pulse_periods if len(v)]) if any(len(v) for v in pulse_periods) else None
        if periods is not None and len(periods):
            out["measured_fps"] = 1e9 / float(np.median(periods))
        out["missed_triggers"] = pulse_gaps

    # Camera clock against the host wall clock: how far the two crystals drift
    # apart. Only diagnostic; nothing downstream uses the host clock.
    both = (cam_ns > 0) & (tab["system_ns"] > 0)
    if int(np.count_nonzero(both)) >= 100:
        cam = cam_ns[both].astype(np.float64)
        sysn = tab["system_ns"][both].astype(np.float64)
        if cam[-1] - cam[0] > 1e9:
            slope = np.polyfit((cam - cam[0]) / 1e9, (sysn - cam) / 1e9, 1)[0]
            out["host_clock_drift_ppm"] = float(slope) * 1e6
            out["host_latency_us"] = {
                "median": float(np.nanmedian(tab["latency_us"])),
                "p99": float(np.nanpercentile(tab["latency_us"], 99)),
                "max": float(np.nanmax(tab["latency_us"])),
            } if np.isfinite(tab["latency_us"]).any() else None

    if all_dt:
        dt = np.concatenate(all_dt)
        period = 1e9 / (out["measured_fps"] or nominal_fps or 30.0)
        dev = np.abs(dt - period)
        # Steps across a gap are long on purpose; judge CFR on the rest.
        inliers = dev[dt < period * 1.5]
        out["jitter"] = {
            "period_ms": period / 1e6,
            "max_abs_deviation_ms": float(dev.max()) / 1e6,
            "max_abs_deviation_ms_excluding_gaps": (float(inliers.max()) / 1e6
                                                    if inliers.size else 0.0),
            "p99_abs_deviation_ms": float(np.percentile(dev, 99)) / 1e6,
            "sd_ms": float(dt.std()) / 1e6,
        }
        tol = period * CFR_TOLERANCE_FRACTION
        out["cfr_ok"] = bool(out["frames_missing"] == 0
                             and (not inliers.size or inliers.max() <= tol)
                             and len(out["segments"]) <= 1)
        if not out["cfr_ok"]:
            out["problems"].append(
                "frame times are NOT a constant grid: "
                + ", ".join(filter(None, [
                    f"{out['frames_missing']} frame(s) missing" if out["frames_missing"] else "",
                    f"{len(out['segments'])} segments (camera reconnected)" if len(out["segments"]) > 1 else "",
                    (f"jitter up to {float(inliers.max()) / 1e6:.1f} ms"
                     if inliers.size and inliers.max() > tol else ""),
                ])))
    if out.get("host_clock_drift_ppm") is not None and abs(out["host_clock_drift_ppm"]) > DRIFT_WARN_PPM:
        out["problems"].append(
            f"camera and PC clocks drift apart by {out['host_clock_drift_ppm']:.0f} ppm "
            f"({abs(out['host_clock_drift_ppm']) * 3.6:.1f} ms per hour); frame times follow the CAMERA")
    return out


def write_timestamps_v2(path: Path, tab: dict) -> int:
    """Matroska v2 timestamp file: one real frame time per line, in ms from
    the first frame, in the video's frame order.

    This is the exact timing ffmpeg's CLI cannot put into a stream copy (it can
    only compute timestamps from an expression, not read a per-frame list). The
    file is written next to the video so the timing is never lost, and can be
    applied losslessly later:
        mkvmerge -o timed.mkv --timestamps 0:<this file> <video>"""
    if not tab["n"]:
        return 0
    t = np.where(tab["frame_ns"] > 0, tab["frame_ns"], tab["system_ns"]).astype(np.float64)
    if not (t > 0).all():
        return 0
    ms = (t - t[0]) / 1e6
    # mkvmerge needs strictly increasing times; equal times can only come from
    # a clock that did not move, never from two real exposures.
    ms = np.maximum.accumulate(ms + np.arange(len(ms)) * 1e-6)
    tmp = Path(path).with_name(Path(path).name + ".partial")
    with open(tmp, "w", encoding="ascii", newline="\n") as f:
        f.write("# timestamp format v2\n")
        for v in ms:
            f.write(f"{v:.6f}\n")
    os.replace(tmp, path)
    return int(len(ms))


def timing_report_text(root: Path, res: dict) -> str:
    L = [f"{APP_NAME} - frame timing report",
         f"recording : {Path(root).name}",
         f"written   : {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
         f"time base : {res['time_source']}",
         ""]
    L.append(f"frames in metadata        : {res['frames_in_metadata']:,}")
    L.append(f"frames missing (FrameID)  : {res['frames_missing']:,}")
    if res.get("measured_fps"):
        L.append(f"nominal frame rate        : {res['nominal_fps']:.6f} fps")
        L.append(f"MEASURED frame rate       : {res['measured_fps']:.6f} fps "
                 f"(from the camera clock, dropped frames accounted for)")
        L.append(f"drift vs nominal          : {res['drift_vs_nominal_ppm']:+.0f} ppm "
                 f"({res.get('seconds_lost_per_hour_vs_nominal', 0.0):+.2f} s per hour of video)")
    if res.get("host_clock_drift_ppm") is not None:
        L.append(f"camera vs PC clock        : {res['host_clock_drift_ppm']:+.0f} ppm "
                 f"({res['host_clock_drift_ppm'] * 3.6:+.1f} ms per hour)")
    j = res.get("jitter")
    if j:
        L.append("")
        L.append(f"frame interval            : {j['period_ms']:.4f} ms expected")
        L.append(f"  worst deviation         : {j['max_abs_deviation_ms_excluding_gaps']:.3f} ms "
                 f"(excluding gaps; {j['max_abs_deviation_ms']:.3f} ms including them)")
        L.append(f"  99th percentile / sd    : {j['p99_abs_deviation_ms']:.3f} ms / {j['sd_ms']:.3f} ms")
        L.append(f"  constant-rate video OK  : {'yes' if res['cfr_ok'] else 'NO - see below'}")
    if len(res["segments"]) > 1 or res["segments"]:
        L.append("")
        L.append("segments (one per uninterrupted run of the camera clock):")
        for s in res["segments"]:
            L.append(f"  [{s['segment']}] {s['frames']:,} frames"
                     + (f", {s.get('duration_s', 0):.3f} s, {s.get('measured_fps', float('nan')):.6f} fps, "
                        f"dt {s.get('dt_ms_min', 0):.3f}..{s.get('dt_ms_max', 0):.3f} ms "
                        f"(median {s.get('dt_ms_median', 0):.3f})" if "duration_s" in s else ""))
            if "first_utc" in s:
                L.append(f"       {s['first_utc']}  ->  {s['last_utc']}")
    if res["gaps"]:
        L.append("")
        L.append(f"frame drops ({len(res['gaps'])} place(s), {res['frames_missing']} frame(s)):")
        for g in res["gaps"][:50]:
            L.append(f"  after FrameID {g['after_frame_id']} -> {g['next_frame_id']}: "
                     f"{g['missing']} missing  [{g['chunk']}]"
                     + (f"  {g['utc']}" if g.get("utc") else ""))
        if len(res["gaps"]) > 50:
            L.append(f"  ... and {len(res['gaps']) - 50} more (see timing_report.json)")
    if res["problems"]:
        L.append("")
        L.append("WHAT TO KNOW:")
        for p in res["problems"]:
            L.append(f"  - {p}")
    else:
        L.append("")
        L.append("No drops, no clock breaks, frame times on a constant grid.")
    L.append("")
    L.append("The per-frame table is the authority: frame_time_ns / frame_time_utc in the")
    L.append("metadata CSV. The video's own frame times are a regular grid at the MEASURED")
    L.append("rate; where this report says the capture was not constant-rate, use the CSV")
    L.append("(or apply the v2 timestamp file with mkvmerge) instead of the video's clock.")
    return "\n".join(L) + "\n"


def real_timestamps_readme(root: Path, res: dict) -> str:
    """Left in the recording folder when the capture was not constant-rate, so
    whoever analyses the video a year from now knows the video's own clock is
    an approximation and where the exact times are."""
    name = Path(root).name
    ts = res.get("timestamps_v2_file") or f"{name}_timestamps_v2.txt"
    video = (res.get("video_file") or "the joined video file")
    return f"""REAL FRAME TIMES - {name}
{'=' * (18 + len(name))}

This recording was NOT captured at a constant frame rate:

{chr(10).join('  - ' + p for p in (res.get('problems') or ['see timing_report.txt']))}

The video file's own clock is a REGULAR GRID at {res.get('measured_fps') or 0:.6f} frames per
second (the rate the camera's clock actually ran at, which is why it is not
exactly the nominal rate). A regular grid cannot express a dropped frame or a
camera reconnect, so for those places the video's clock is approximate.

The exact time of every single frame is recorded, twice:

  1. {name}_metadata.csv
       frame_time_ns  / frame_time_utc   <- THE time of each frame
       These come from the camera's own hardware timestamp, latched in the
       camera at exposure start. Windows' scheduling jitter (3-50 ms under
       load) does not affect them. This file is the authority.

  2. {ts}
       The same times as a Matroska v2 timestamp file.

To get a video whose own clock is exact frame by frame, apply (2) to the video
with MKVToolNix (https://mkvtoolnix.download). It is a lossless remux: the
picture data is copied, only the frame times are replaced.

    mkvmerge -o "{name}_realtime.mkv" --timestamps "0:{ts}" "{video}"

ffmpeg cannot do this step: its command line can only compute frame times from
a formula, not read a per-frame list, which is why the video carries the exact
measured rate and the per-frame times live beside it.

See timing_report.txt for drops, jitter and clock drift of this recording.
"""


def run_timing_report(folder: Path, fps: float | None = None) -> dict:
    """Read a finished recording's metadata and write timing_report.txt,
    timing_report.json and the Matroska v2 timestamp file beside it."""
    root = Path(folder)
    paths = metadata_csv_paths(root)
    summary = read_json(root / "recording_summary.json") or {}
    if fps is None:
        fps = float(summary.get("fps") or (summary.get("joined") or {}).get("fps") or DEFAULT_FPS)
    tab = read_frame_table(paths)
    res = analyse_frame_timing(tab, fps)
    res["metadata_files"] = [p.name for p in paths]
    res["recording"] = root.name
    ts_path = root / f"{root.name}_timestamps_v2.txt"
    res["timestamps_v2_file"] = ts_path.name if write_timestamps_v2(ts_path, tab) else None
    joined = summary.get("joined") or {}
    res["video_file"] = joined.get("file")
    res["video_frame_rate"] = joined.get("video_frame_rate")
    atomic_write_json(root / "timing_report.json", stamp(res))
    (root / "timing_report.txt").write_text(timing_report_text(root, res), encoding="utf-8")
    if res.get("timestamps_v2_file") and res.get("cfr_ok") is False:
        (root / REAL_TIMESTAMPS_FILE).write_text(real_timestamps_readme(root, res), encoding="utf-8")
    log.info(f"Timing report written: {root / 'timing_report.txt'}")
    return res
