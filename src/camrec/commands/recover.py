"""`camrec recover DIR [--mixed cpu|keep|ask]`: finish unfinished recordings under DIR (depth <= 3).

Live recordings (their `.recording_active` lock is held) are never touched. Exit 0 when every recording found
is finished (no RAW left, every recording joined); 1 otherwise (the data is kept as it is).
"""

from __future__ import annotations

import sys
from argparse import Namespace
from pathlib import Path

from camrec.commands._common import headless_logging


def run(args: Namespace) -> int:
    from camrec.controller.recovery import recover

    folder = Path(args.path)
    if not folder.exists():
        print(f"camrec recover: {folder} does not exist", file=sys.stderr)
        return 2
    headless_logging(args)
    try:
        rep = recover(folder, mixed=args.mixed, progress=lambda m: print(m, file=sys.stderr))
    except RuntimeError as exc:
        print(f"camrec recover: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("camrec recover: interrupted; the RAW chunks are kept.", file=sys.stderr)
        return 130
    print(f"camrec recover: {len(rep.recordings)} recording(s) checked, {len(rep.live)} live (not touched); "
          f"{rep.verified_chunks} chunk(s) verified, {rep.joined} joined; {len(rep.remaining_raw)} RAW chunk(s) "
          f"left, {len(rep.unjoined)} recording(s) not joined, {rep.join_errors} join error(s).", file=sys.stderr)
    return 0 if rep.ok else 1
