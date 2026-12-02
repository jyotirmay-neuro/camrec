"""Per-frame quality check of a decoded frame against its RAW (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import cv2
import numpy as np


def frame_quality(dec: memoryview, raw: memoryview) -> tuple[float, float, int]:
    """(PSNR dB, mean bias decoded-raw, max abs error) of one Mono8 frame.
    cv2 does the arithmetic in C without temporary arrays."""
    d = np.frombuffer(dec, np.uint8)
    r = np.frombuffer(raw, np.uint8)
    n = d.size
    sse = cv2.norm(d, r, cv2.NORM_L2SQR)
    maxabs = int(cv2.norm(d, r, cv2.NORM_INF))
    bias = (cv2.sumElems(d)[0] - cv2.sumElems(r)[0]) / n
    psnr = 99.0 if sse == 0 else min(99.0, 10.0 * np.log10(65025.0 * n / sse))
    return float(psnr), float(bias), maxabs
