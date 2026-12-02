"""Measured encoder speed table, speed estimates, backlog sizing and GPU names (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import numpy as np

from camrec.core.config import is_gpu_encoder
from camrec.core.user_settings import load_user_settings
from camrec.platform.compat import CREATE_NO_WINDOW, IS_WINDOWS


def speed_key(encoder: str, preset: str) -> str:
    """Key of an encoder setting in the measured speed table."""
    return f"gpu:{encoder}" if is_gpu_encoder(encoder) else (preset or "-")


def encoder_fps_estimate(codec: str, preset: str, width: int, height: int, speed: dict | None) -> float | None:
    """Encode + check frames/s of this PC for these settings, scaled from
    the CHECK this PC measurement; None if never measured."""
    if not speed or not speed.get("pixels"):
        return None
    v = (speed.get(codec) or {}).get(preset or "-")
    return None if not v else v * speed["pixels"] / max(1, width * height)


def backlog_bytes(raw_rate_bps: float, fps: float, enc_fps: float | None, max_s: float) -> float:
    """RAW waiting on disk at the end of the recording when the encoder is
    slower than the camera. Frames are never lost for this: the disk is the
    buffer. It only has to fit."""
    if not enc_fps or enc_fps >= fps:
        return 0.0
    return raw_rate_bps * max_s * (1.0 - enc_fps / fps)


def machine_id() -> str:
    import platform
    return f"{platform.node()}|{platform.processor()}|{os.cpu_count()}"


def saved_speed_table() -> dict | None:
    """The encoder speed table CHECK this PC measured, if it was measured on
    THIS PC (the portable folder is copied between PCs)."""
    t = load_user_settings().get("encoder_speed")
    return t if isinstance(t, dict) and t.get("machine") == machine_id() else None


def _synthetic_raw(path: Path, w: int, h: int, n: int):
    """Noisy IR-like frames with a moving bright blob."""
    rng = np.random.default_rng(0)
    yy, xx = np.mgrid[0:h, 0:w]
    bg = 70 + 40 * np.exp(-((xx - w / 2) ** 2 + (yy - h / 2) ** 2) / (2 * (0.35 * w) ** 2))
    r2 = (0.03 * w) ** 2
    with open(path, "wb") as f:
        for i in range(n):
            img = bg.copy()
            cx, cy = w * (0.2 + 0.6 * i / max(n, 1)), h * (0.5 + 0.2 * np.sin(i / 15))
            img[(xx - cx) ** 2 + (yy - cy) ** 2 < r2] = 190
            f.write(np.clip(img + rng.normal(0, 3, (h, w)), 0, 255).astype(np.uint8).tobytes())


def gpu_names() -> list[str]:
    """Graphics chips Windows reports (for information only; what counts is
    whether the GPU encoder passes probe_gpu_encoders)."""
    if not IS_WINDOWS:
        return []
    try:
        cp = subprocess.run(["powershell", "-NoProfile", "-Command",
                             "(Get-CimInstance Win32_VideoController).Name"],
                            capture_output=True, text=True, timeout=20, creationflags=CREATE_NO_WINDOW)
        return [x.strip() for x in cp.stdout.splitlines() if x.strip()]
    except Exception:
        return []
