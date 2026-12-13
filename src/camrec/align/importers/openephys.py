"""Open Ephys Binary TTL event reader (structure.oebin and event NPY files)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from camrec.align.importers.digital import DigitalSignal


def read_digital(path: str | Path) -> DigitalSignal:
    path = Path(path)
    meta = json.loads(path.read_text(encoding="utf-8"))
    root = path.parent
    default_rate = next((float(c["sample_rate"]) for c in meta.get("continuous", ())
                         if c.get("sample_rate")), 0.0)
    events: dict[str, list[tuple[float, int]]] = {}
    rates: set[float] = set()
    for entry in meta.get("events", ()):
        folder = root / "events" / entry.get("folder_name", "")
        state_path = folder / "states.npy"
        if not state_path.exists():
            state_path = folder / "channel_states.npy"
        if not state_path.exists():
            continue
        states = np.load(state_path, allow_pickle=False)
        timestamp_path = folder / "timestamps.npy"
        rate = float(entry.get("sample_rate") or default_rate)
        if timestamp_path.exists():
            times = np.load(timestamp_path, allow_pickle=False)
        else:
            if rate <= 0:
                raise ValueError(f"{folder}: sample rate is absent")
            times = np.load(folder / "sample_numbers.npy", allow_pickle=False) / rate
        if len(states) != len(times):
            raise ValueError(f"{folder}: states and timestamps have different lengths")
        if rate > 0:
            rates.add(rate)
        for state, at in zip(states, times, strict=True):
            line = abs(int(state))
            if line == 0:
                continue
            events.setdefault(f"TTL{line}", []).append((float(at), int(state > 0)))
    if not events:
        raise ValueError("Open Ephys recording has no TTL event channels")
    if len(rates) > 1:
        raise ValueError("Open Ephys TTL streams have different sample rates; select one stream")
    rate = next(iter(rates), default_rate)
    if rate <= 0:
        raise ValueError("Open Ephys TTL sample rate is absent")
    return DigitalSignal(rate, events)
