"""NI TDMS digital waveform channels through npTDMS."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from camrec.align.importers.digital import DigitalSignal


def read_digital(path: str | Path) -> DigitalSignal:
    try:
        from nptdms import TdmsFile
    except ImportError as exc:
        raise ImportError("install camrec[daq] to read TDMS files") from exc
    events: dict[str, list[tuple[float, int]]] = {}
    rates: set[float] = set()
    with TdmsFile.open(Path(path)) as tdms:
        for group in tdms.groups():
            for channel in group.channels():
                increment = channel.properties.get("wf_increment")
                if increment is None or float(increment) <= 0:
                    continue
                rate = 1 / float(increment)
                rates.add(rate)
                name = f"{group.name}/{channel.name}"
                previous = False
                edges: list[tuple[float, int]] = []
                offset = float(channel.properties.get("wf_start_offset", 0))
                for start in range(0, len(channel), 1_000_000):
                    levels = np.asarray(channel.read_data(offset=start, length=1_000_000) != 0, dtype=bool)
                    if not len(levels):
                        continue
                    changes = np.flatnonzero(levels[1:] != levels[:-1]) + 1
                    if levels[0] != previous:
                        changes = np.r_[0, changes]
                    edges.extend((offset + (start + int(i)) / rate, int(levels[i])) for i in changes)
                    previous = levels[-1]
                events[name] = edges
    if not events:
        raise ValueError("TDMS file has no timed waveform channels")
    if len(rates) > 1:
        raise ValueError("TDMS digital channels have different sample rates; select one group")
    return DigitalSignal(next(iter(rates)), events)
