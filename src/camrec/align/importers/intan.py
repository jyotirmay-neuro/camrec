"""Intan RHD digital inputs through Neo's RHD reader."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from camrec.align.importers.digital import DigitalSignal


def read_digital(path: str | Path) -> DigitalSignal:
    try:
        from neo.rawio import IntanRawIO
    except ImportError as exc:
        raise ImportError("install camrec[daq] to read Intan RHD files") from exc
    reader = IntanRawIO(filename=str(Path(path)))
    reader.parse_header()
    events: dict[str, list[tuple[float, int]]] = {}
    rate = 0.0
    for stream_index, stream in enumerate(reader.header["signal_streams"]):
        if "digital input" not in str(stream["name"]).lower():
            continue
        stream_id = stream["id"]
        channels = reader.header["signal_channels"]
        names = [str(row["name"]) for row in channels if row["stream_id"] == stream_id]
        rate = float(reader.get_signal_sampling_rate(stream_index=stream_index))
        n = int(reader.get_signal_size(block_index=0, seg_index=0, stream_index=stream_index))
        previous = np.zeros(len(names), dtype=bool)
        for start in range(0, n, 1_000_000):
            stop = min(n, start + 1_000_000)
            chunk = reader.get_analogsignal_chunk(block_index=0, seg_index=0,
                                                  i_start=start, i_stop=stop,
                                                  stream_index=stream_index)
            for col, name in enumerate(names):
                levels = np.asarray(chunk[:, col] != 0, dtype=bool)
                if len(levels) == 0:
                    continue
                changes = np.flatnonzero(levels[1:] != levels[:-1]) + 1
                if levels[0] != previous[col]:
                    changes = np.r_[0, changes]
                events.setdefault(name, []).extend(
                    ((start + int(i)) / rate, int(levels[i])) for i in changes)
                previous[col] = levels[-1]
    if rate <= 0 or not events:
        raise ValueError("Intan RHD file has no digital input stream")
    return DigitalSignal(rate, events)
