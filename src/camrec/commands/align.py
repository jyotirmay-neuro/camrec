"""Align one recording's SyncLink barcode stream to a DAQ event file."""

from __future__ import annotations

import csv
import json
import sys
from argparse import Namespace
from pathlib import Path

from camrec.align.fit import match_and_fit
from camrec.align.importers.events import read_edges
from camrec.core.util import atomic_write_json
from camrec.sync.barcodes import decode


def run(args: Namespace) -> int:
    root = Path(args.recording)
    log = root.parent / "barcode_events.csv"
    try:
        with log.open(newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        if not rows:
            raise ValueError("recording has no barcode edges")
        fmt = rows[0]["format"]
        source = decode(fmt, [(float(r["t_s"]), int(r["level"])) for r in rows])
        target = decode(fmt, read_edges(args.daq, args.channel))
        fit = match_and_fit(source, target)
        report = {"schema_version": "1.0", "format": fmt, "daq": str(Path(args.daq)),
                  "channel": args.channel, "fit": {"offset_s": fit.offset_s,
                                                    "drift_ppm": fit.drift_ppm},
                  "residual_max_s": fit.residual_max_s, "matches": fit.matches}
        atomic_write_json(root / "alignment.json", report)
        print(json.dumps(report))
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"camrec align: {exc}", file=sys.stderr)
        return 1
