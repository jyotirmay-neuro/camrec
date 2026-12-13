"""Affine fit from matching barcode values on two independently sampled clocks."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from camrec.sync.barcodes import Barcode


@dataclass(frozen=True)
class Fit:
    offset_s: float
    drift_ppm: float
    residual_max_s: float
    matches: int

    def to_dict(self) -> dict:
        return {"offset_s": self.offset_s, "drift_ppm": self.drift_ppm,
                "residual_max_s": self.residual_max_s, "matches": self.matches}


def match_and_fit(source: list[Barcode], target: list[Barcode]) -> Fit:
    """Fit target seconds = offset + slope * source seconds.

    Each word value must be unique within both streams. Repeated or missing
    words are discarded; fewer than three matches do not establish a clock.
    """
    def unique(words):
        counts: dict[int, int] = {}
        for word in words:
            counts[word.value] = counts.get(word.value, 0) + 1
        return {word.value: word.t_s for word in words if counts[word.value] == 1}

    left = unique(source)
    right = unique(target)
    keys = sorted(left.keys() & right.keys(), key=left.get)
    if len(keys) < 3:
        raise ValueError("at least three distinct matching barcodes are required")
    x = np.array([left[k] for k in keys], dtype=np.float64)
    y = np.array([right[k] for k in keys], dtype=np.float64)
    slope, offset = np.polyfit(x, y, 1)
    residual = np.abs(y - (offset + slope * x))
    return Fit(float(offset), float((slope - 1) * 1e6), float(residual.max()), len(keys))
