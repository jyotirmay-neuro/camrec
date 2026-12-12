"""Per-frame quality check of a decoded frame against its RAW (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import cv2
import numpy as np

from camrec.core.pixels import spec as pixel_spec


def frame_quality(dec: memoryview, raw: memoryview, *, pixel_format: str = "Mono8") -> tuple[float, float, int]:
    """(PSNR dB, mean bias, max abs error) in the stored format's LSBs."""
    layout = pixel_spec(pixel_format)
    if len(dec) != len(raw) or len(dec) % layout.dtype.itemsize:
        raise ValueError("decoded and RAW frames have different byte lengths")
    if layout.dtype != np.dtype("u1") or layout.channels != 1:
        d = np.frombuffer(dec, layout.dtype).astype(np.float64)
        r = np.frombuffer(raw, layout.dtype).astype(np.float64)
        diff = d - r
        sse = float(np.sum(diff * diff))
        maxabs = int(np.max(np.abs(diff)))
        bias = float(np.mean(diff))
        psnr = 99.0 if sse == 0 else min(99.0, 10.0 * np.log10(layout.psnr_peak ** 2 * d.size / sse))
        return float(psnr), bias, maxabs
    # Preserve the qualified v5.4 Mono8 fast path and its exact rounding.
    d = np.frombuffer(dec, np.uint8)
    r = np.frombuffer(raw, np.uint8)
    n = d.size
    sse = cv2.norm(d, r, cv2.NORM_L2SQR)
    maxabs = int(cv2.norm(d, r, cv2.NORM_INF))
    bias = (cv2.sumElems(d)[0] - cv2.sumElems(r)[0]) / n
    psnr = 99.0 if sse == 0 else min(99.0, 10.0 * np.log10(layout.psnr_peak ** 2 * n / sse))
    return float(psnr), float(bias), maxabs
