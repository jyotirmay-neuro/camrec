"""`camrec timing-report PATH`: write timing_report.txt / timing_report.json for every recording under PATH
(one recording, a session, or a folder of them; v5.4 recordings too). Exit 0 when every report was written."""

from __future__ import annotations

import sys
from argparse import Namespace
from pathlib import Path


def run(args: Namespace) -> int:
    from camrec.controller.recovery import discover
    from camrec.core.timing import metadata_csv_paths, run_timing_report

    folder = Path(args.path)
    if not folder.exists():
        print(f"camrec timing-report: {folder} does not exist", file=sys.stderr)
        return 2
    roots = [r for r in discover(folder) if metadata_csv_paths(r)]
    failed = 0
    for root in roots:
        try:
            res = run_timing_report(root)
        except Exception as exc:  # noqa: BLE001 - report every recording, then fail
            failed += 1
            print(f"{root}: timing report failed: {exc}", file=sys.stderr)
            continue
        fps = res.get("measured_fps")
        print(f"{root}: {res.get('frames_in_metadata', 0)} frames, measured "
              f"{fps:.6f} fps" if fps else f"{root}: {res.get('frames_in_metadata', 0)} frames, no camera clock")
    if not roots:
        print(f"camrec timing-report: no recordings with metadata under {folder}", file=sys.stderr)
    return 1 if failed else 0
