"""Recorder video metadata adapter for NeuroConv workflows."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from camrec.export.nwb import frame_times_ns


class RecorderVideoInterface:
    """Expose timestamps and the verified video without loading its frames."""

    def __init__(self, recording: str | Path):
        self.recording = Path(recording)

    def get_timestamps(self) -> list[np.ndarray]:
        times = frame_times_ns(self.recording)
        return [np.asarray(times, dtype=np.float64) / 1e9]
