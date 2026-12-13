"""SpikeGLX NI-DAQ digital words from a .nidq.meta/.nidq.bin pair."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from camrec.align.importers.digital import DigitalSignal


def read_digital(path: str | Path) -> DigitalSignal:
    path = Path(path)
    meta = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            meta[key.lstrip("~")] = value.strip()
    rate = float(meta["niSampRate"])
    n_channels = int(meta["nSavedChans"])
    counts = [int(v) for v in meta["snsMnMaXaDw"].split(",")]
    if len(counts) != 4 or counts[3] < 1 or rate <= 0 or n_channels <= 0:
        raise ValueError("SpikeGLX NI metadata has no digital word channels")
    binary = path.with_suffix(".bin")
    raw = np.memmap(binary, dtype="<i2", mode="r")
    if len(raw) % n_channels:
        raise ValueError("SpikeGLX NI binary length is not a whole number of samples")
    samples = raw.reshape(-1, n_channels)
    start = counts[0] + counts[1] + counts[2]
    if start + counts[3] > n_channels:
        raise ValueError("SpikeGLX digital word indices exceed saved channels")
    events: dict[str, list[tuple[float, int]]] = {}
    for word_index in range(counts[3]):
        words = samples[:, start + word_index].view(np.uint16)
        for bit in range(16):
            name = f"XD{word_index * 16 + bit}"
            levels = (words & (1 << bit)) != 0
            changes = np.flatnonzero(levels[1:] != levels[:-1]) + 1
            events[name] = [(int(i) / rate, int(levels[i])) for i in changes]
    return DigitalSignal(rate, events)
