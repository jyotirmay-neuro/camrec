"""Small CSV/NPY edge-event interchange used by camrec's alignment CLI."""

from __future__ import annotations

import csv
from pathlib import Path

import numpy as np


def read_edges(path: str | Path, channel: str) -> list[tuple[float, int]]:
    path = Path(path)
    external = {".oebin": "openephys", ".meta": "spikeglx",
                ".rhd": "intan", ".tdms": "tdms"}
    if path.suffix.lower() in external:
        from importlib import import_module

        importer = import_module(f"camrec.align.importers.{external[path.suffix.lower()]}")
        return importer.read_digital(path).edges(channel)
    if path.suffix.lower() == ".csv":
        with path.open(newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
    elif path.suffix.lower() == ".npy":
        data = np.load(path, allow_pickle=False)
        if not {"t_s", "channel", "level"} <= set(data.dtype.names or ()):
            raise ValueError("NPY events need t_s, channel and level fields")
        rows = [{"t_s": row["t_s"], "channel": row["channel"], "level": row["level"]} for row in data]
    else:
        raise ValueError(f"unsupported DAQ event file {path.suffix!r}")
    edges = [(float(row["t_s"]), int(row["level"])) for row in rows
             if str(row["channel"]) == channel]
    if not edges:
        raise ValueError(f"DAQ channel {channel!r} has no events")
    return sorted(edges)
