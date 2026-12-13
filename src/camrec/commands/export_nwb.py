"""Export one verified recording to NWB."""

from __future__ import annotations

import json
import sys
from argparse import Namespace

from camrec.export.nwb import export


def run(args: Namespace) -> int:
    try:
        report = export(args.recording, args.out, timebase=args.timebase, archive=args.archive)
        print(json.dumps(report))
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"camrec export-nwb: {exc}", file=sys.stderr)
        return 1
