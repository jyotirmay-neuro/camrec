"""Codec arguments, GPU encoder probing and encoder/preset choice (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from camrec.core.config import (
    CODECS,
    DEFAULT_PRESET,
    FAKE_GPU_ENCODER,
    GOP_FRAMES,
    GPU_ENCODERS,
    GPU_PROBE_TIMEOUT_S,
    GPU_QUALITY,
    GPU_VARIANTS,
    LOSSY_PRESETS,
    MAX_MEAN_BIAS,
    MIN_FRAME_PSNR_DB,
    PRESET_SPEED_MARGIN,
    is_gpu_encoder,
)
from camrec.core.ffmpeg import detect, fps_mode_args, version_tuple_of
from camrec.core.speed import _synthetic_raw, encoder_fps_estimate
from camrec.core.verify import frame_quality
from camrec.platform.compat import BELOW_NORMAL_PRIORITY_CLASS, CREATE_NO_WINDOW, IS_WINDOWS


def video_settings(codec: str | None, preset: str | None, crf,
                   encoder: str | None = None) -> tuple[str, str, float | None, str]:
    """Normalise (codec, preset, quality, encoder) read from a JSON file."""
    codec = codec if codec in CODECS else "FFV1"
    if CODECS[codec]["lossless"]:
        return codec, "", None, CODECS[codec]["lib"]
    gpu_names = {e for _, e in GPU_ENCODERS.get(codec, ())}
    if encoder in gpu_names:
        preset = preset if preset in GPU_VARIANTS else GPU_VARIANTS[-1]
        default_q = GPU_QUALITY[encoder]
    else:
        encoder = CODECS[codec]["lib"]
        preset = preset if preset in LOSSY_PRESETS else DEFAULT_PRESET
        default_q = CODECS[codec]["crf"]
    try:
        crf = float(crf)
    except (TypeError, ValueError):
        crf = float(default_q)
    return codec, preset, crf, encoder


def ffv1_args(width: int, height: int) -> list[str]:
    """FFV1 level 3, every frame a keyframe, CRC per slice. Golomb-Rice coder:
    measured ~2x faster than the range coder on noisy IR frames at the same
    size, which is what lets one laptop CPU keep up with 30 fps encode plus
    full decode verification."""
    m = min(width, height)
    slices = 24 if m >= 600 else (16 if m >= 256 else 4)
    return ["-c:v", "ffv1", "-level", "3", "-coder", "rice", "-context", "0",
            "-g", "1", "-slices", str(slices), "-slicecrc", "1"]


def lossy_args(codec: str, preset: str, crf: float) -> list[str]:
    """H.265 / H.264, constant quality, 8-bit 4:2:0 (what EthoVision, Windows
    and every ffmpeg-based tool decode). Full range: grey 0..255 is stored as
    luma 0..255 unchanged (limited range would squeeze it into 16..235).
    Closed GOP of GOP_FRAMES with fixed keyframes: exact seeking, and chunks
    with identical settings can be joined by stream copy."""
    common = ["-vf", "scale=in_range=pc:out_range=pc,format=yuv420p", "-color_range", "pc",
              "-preset", preset, "-crf", f"{crf:g}"]
    if codec == "H265":
        return ["-c:v", "libx265", *common, "-x265-params",
                f"keyint={GOP_FRAMES}:min-keyint={GOP_FRAMES}:scenecut=0:open-gop=0:"
                "range=full:log-level=error"]
    if codec == "H264":
        return ["-c:v", "libx264", *common, "-profile:v", "high",
                "-g", str(GOP_FRAMES), "-keyint_min", str(GOP_FRAMES), "-sc_threshold", "0"]
    raise ValueError(f"not a lossy codec: {codec}")


def gpu_args(encoder: str, variant: str, q: float) -> list[str]:
    """GPU encoder, constant quality, same picture path as the CPU encoders:
    full-range 8-bit 4:2:0 (nv12, which every GPU encoder takes), fixed
    keyframe interval, every keyframe an IDR (exact seeking, clean joins)."""
    vf = ["-vf", "scale=in_range=pc:out_range=pc,format=nv12", "-color_range", "pc"]
    q = float(q)
    if encoder == FAKE_GPU_ENCODER:         # test rigs only: the CPU H.264 path under a GPU name
        return lossy_args("H264", "veryfast", q)
    hq = variant == "hq"
    if encoder.endswith("_nvenc"):
        return vf + ["-c:v", encoder, "-preset", "p5" if hq else "p4", "-tune", "hq",
                     "-rc", "vbr", "-cq", f"{q:g}", "-b:v", "0", "-g", str(GOP_FRAMES),
                     "-forced-idr", "1", "-bf", "2" if hq else "0"] + (["-temporal-aq", "1"] if hq else [])
    if encoder.endswith("_qsv"):
        return vf + ["-c:v", encoder, "-preset", "slower" if hq else "medium",
                     "-global_quality", f"{q:g}",
                     *(["-look_ahead", "0"] if encoder == "h264_qsv" else []),
                     "-g", str(GOP_FRAMES), "-idr_interval", "0", "-bf", "2" if hq else "0"]
    if encoder.endswith("_amf"):
        qi = int(round(q))
        a = vf + ["-c:v", encoder, "-quality", "quality" if hq else "balanced",
                  "-rc", "cqp", "-qp_i", str(qi), "-qp_p", str(qi + 2), "-g", str(GOP_FRAMES)]
        if encoder == "h264_amf":
            a += ["-qp_b", str(qi + 4), "-bf", "2" if hq else "0"]
        return a
    if encoder.endswith("_vaapi"):
        return ["-vf", "scale=in_range=pc:out_range=pc,format=nv12,hwupload", "-color_range", "pc",
                "-c:v", encoder, "-rc_mode", "CQP", "-global_quality", f"{q:g}",
                "-g", str(GOP_FRAMES), "-bf", "2" if hq else "0"]
    if encoder.endswith("_videotoolbox"):
        return ["-vf", "scale=in_range=pc:out_range=pc,format=nv12", "-color_range", "pc",
                "-c:v", encoder, "-q:v", f"{q:g}", "-g", str(GOP_FRAMES),
                "-bf", "2" if hq else "0"]
    raise ValueError(f"not a GPU encoder: {encoder}")


def gpu_input_args(encoder: str) -> list[str]:
    """Initialize a VAAPI upload device before the input is opened."""
    return ["-init_hw_device", "vaapi=camrec", "-filter_hw_device", "camrec"] if encoder.endswith("_vaapi") else []


def registered() -> tuple[str, ...]:
    return tuple(name for variants in GPU_ENCODERS.values() for _vendor, name in variants)


@dataclass(frozen=True)
class ProbeResult:
    state: str
    reason: str


def _vaapi_render_device_available() -> bool:
    """An FFmpeg encoder listing alone does not establish a usable VAAPI device."""
    return any(os.access(node, os.R_OK | os.W_OK)
               for node in Path("/dev/dri").glob("renderD*"))


def probe(encoder: str) -> ProbeResult:
    if encoder not in registered():
        raise ValueError(f"unknown hardware encoder {encoder}")
    if encoder.endswith("_vaapi") and not sys.platform.startswith("linux"):
        return ProbeResult("absent", "VAAPI needs Linux and an accessible render device")
    if encoder.endswith("_vaapi") and not _vaapi_render_device_available():
        return ProbeResult("absent", "VAAPI render device is absent or inaccessible")
    if encoder.endswith("_videotoolbox") and sys.platform != "darwin":
        return ProbeResult("absent", "VideoToolbox needs macOS")
    ffmpeg = detect().ffmpeg
    if not ffmpeg:
        return ProbeResult("absent", "ffmpeg is unavailable")
    cp = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=10)
    if not any(line.split()[1:2] == [encoder] for line in cp.stdout.splitlines()):
        return ProbeResult("absent", f"{encoder} is not in this ffmpeg build")
    codec = "H265" if encoder.startswith("hevc_") else "H264"
    result = probe_gpu_encoders(ffmpeg, codecs=(codec,), only=encoder)
    if result.get(codec):
        return ProbeResult("verified", "test encode and every-frame decode check passed")
    return ProbeResult("failed", "; ".join(result["_notes"][-2:]) or "test encode failed")


def encoder_args(codec: str, preset: str, crf, width: int, height: int, encoder: str = "") -> list[str]:
    if CODECS[codec]["lossless"]:
        return ffv1_args(width, height)
    if is_gpu_encoder(encoder):
        return gpu_args(encoder, preset, crf)
    return lossy_args(codec, preset, crf)


def encoder_label(codec: str, encoder: str, preset: str, crf) -> str:
    if CODECS[codec]["lossless"]:
        return "FFV1 (bit-exact)"
    where = (f"GPU {encoder}" if is_gpu_encoder(encoder) else f"CPU {CODECS[codec]['lib']}")
    q = "CQ" if (encoder or "").endswith("_nvenc") else (
        "QP" if (encoder or "").endswith("_amf") else ("ICQ" if (encoder or "").endswith("_qsv") else "CRF"))
    return f"{CODECS[codec]['name']} {where}, {q} {crf:g}, preset '{preset}'"


def probe_gpu_encoders(ffmpeg: str, codecs=("H265", "H264"), w: int = 640, h: int = 480,
                       n: int = 45, only: str | None = None) -> dict:
    """GPU availability check. For each codec, the first GPU encoder (and
    variant) that opens on this PC AND decodes back to n frames that pass
    the same per-frame check as a real chunk. Returns
    {codec: {"encoder", "vendor", "preset", "quality"} or None,
     "_notes": [why the others were not used]}."""
    import tempfile
    flags = (CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS) if IS_WINDOWS else 0
    out = {"_notes": []}
    fb = w * h
    with tempfile.TemporaryDirectory() as td:
        raw, vid = Path(td) / "p.raw", Path(td) / "p.mkv"
        _synthetic_raw(raw, w, h, n)
        for codec in codecs:
            out[codec] = None
            for vendor, enc in GPU_ENCODERS.get(codec, ()):
                if only is not None and enc != only:
                    continue
                if enc.endswith("_vaapi") and not sys.platform.startswith("linux"):
                    continue
                if enc.endswith("_videotoolbox") and sys.platform != "darwin":
                    continue
                for variant in GPU_VARIANTS:
                    q = GPU_QUALITY[enc]
                    try:
                        vid.unlink(missing_ok=True)
                        cp = subprocess.run(
                            [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                             *gpu_input_args(enc),
                             "-f", "rawvideo", "-pix_fmt", "gray", "-video_size", f"{w}x{h}", "-framerate", "30",
                             "-i", str(raw), *fps_mode_args(version_tuple_of(ffmpeg)), *gpu_args(enc, variant, q),
                             "-f", "matroska", str(vid)],
                            capture_output=True, text=True, errors="replace", timeout=GPU_PROBE_TIMEOUT_S,
                            creationflags=flags)
                        if cp.returncode or not vid.exists():
                            why = (cp.stderr.strip().splitlines() or ["no output"])[-1][:160]
                            out["_notes"].append(f"{vendor} {enc} ({variant}): does not open - {why}")
                            continue
                        dec = subprocess.run(
                            [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(vid),
                             *fps_mode_args(version_tuple_of(ffmpeg)), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                            capture_output=True, timeout=GPU_PROBE_TIMEOUT_S, creationflags=flags).stdout
                        if len(dec) != n * fb:
                            out["_notes"].append(f"{vendor} {enc} ({variant}): {len(dec) // fb} of {n} frames came back")
                            continue
                        bad = None
                        with open(raw, "rb") as rf:
                            for i in range(n):
                                psnr, bias, _ = frame_quality(memoryview(dec)[i * fb:(i + 1) * fb],
                                                              memoryview(rf.read(fb)))
                                if psnr < MIN_FRAME_PSNR_DB or abs(bias) > MAX_MEAN_BIAS:
                                    bad = f"frame {i}: PSNR {psnr:.1f} dB, bias {bias:+.2f}"
                                    break
                        if bad:
                            out["_notes"].append(f"{vendor} {enc} ({variant}): wrong picture - {bad}")
                            continue
                        out[codec] = {"encoder": enc, "vendor": vendor, "preset": variant, "quality": q}
                        break
                    except subprocess.TimeoutExpired:
                        out["_notes"].append(f"{vendor} {enc} ({variant}): no answer in {GPU_PROBE_TIMEOUT_S} s")
                    except Exception as exc:
                        out["_notes"].append(f"{vendor} {enc} ({variant}): {exc}")
                if out[codec]:
                    break
    return out


def choose_encoder(codec: str, choice: str, width: int, height: int, fps: float,
                   speed: dict | None, gpu: dict | None) -> tuple[str, str, float | None, str]:
    """(encoder, preset, quality, reason) for one recording.
    auto: CPU when this PC's CPU keeps up (smallest files), else the GPU
          (if it passed the availability check), else the CPU anyway (the
          RAW backlog is finished after the recording).
    cpu / gpu: as asked; gpu falls back to the CPU if no GPU works."""
    if CODECS[codec]["lossless"]:
        return CODECS[codec]["lib"], "", None, "lossless"
    g = (gpu or {}).get(codec)
    cpu_preset, cpu_why = choose_preset(codec, width, height, fps, speed)
    # At tiny frame sizes the usual CRF spends too few bits on independent
    # sensor-noise samples to meet the per-frame verification floor.
    quality = min(float(CODECS[codec]["crf"]), 10.0) if width * height <= 8192 else float(CODECS[codec]["crf"])
    cpu = (CODECS[codec]["lib"], cpu_preset, quality)
    gpu_pick = (g["encoder"], g["preset"], float(g["quality"])) if g else None
    if choice == "cpu":
        return (*cpu, f"CPU chosen; {cpu_why}")
    if choice == "gpu":
        if gpu_pick:
            return (*gpu_pick, f"GPU chosen: {g['vendor']} {g['encoder']} passed the check on this PC")
        return (*cpu, "GPU chosen but no GPU encoder works on this PC; using the CPU")
    cpu_fps = encoder_fps_estimate(codec, cpu_preset, width, height, speed)
    if cpu_fps is not None and cpu_fps >= PRESET_SPEED_MARGIN * fps:
        return (*cpu, f"auto: the CPU keeps up ({cpu_why})")
    if gpu_pick:
        why = ("CPU speed never measured" if cpu_fps is None else f"CPU only ~{cpu_fps:.0f} fps")
        return (*gpu_pick, f"auto: {why}, using the GPU ({g['vendor']} {g['encoder']}, checked on this PC)")
    return (*cpu, f"auto: no working GPU; {cpu_why}")


def choose_preset(codec: str, width: int, height: int, fps: float, speed: dict | None) -> tuple[str, str]:
    """Slowest (= smallest file) preset that this PC runs fast enough, from
    the table CHECK this PC measured. Returns (preset, reason)."""
    if CODECS[codec]["lossless"]:
        return "", "lossless"
    table = (speed or {}).get(codec) or {}
    ref_px = (speed or {}).get("pixels")
    if not table or not ref_px:
        return DEFAULT_PRESET, "default: this PC was never measured (run CHECK this PC)"
    need = PRESET_SPEED_MARGIN * fps
    scale = ref_px / max(1, width * height)
    for p in LOSSY_PRESETS:
        if p in table and table[p] * scale >= need:
            return p, f"{table[p] * scale:.0f} fps measured for {width}x{height}, needs {need:.0f}"
    p = LOSSY_PRESETS[-1]
    got = table.get(p, 0) * scale
    return p, (f"fastest preset only {got:.0f} fps for {width}x{height} (needs {need:.0f}): the "
               "encoder will fall behind and catch up after the recording")
