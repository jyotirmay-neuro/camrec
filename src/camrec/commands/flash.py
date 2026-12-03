"""`camrec flash`: pack manifest and SHA-256 checked before any upload."""

from __future__ import annotations

import sys
from pathlib import Path

from camrec.sync.flash import FlashError, flash


def run(args) -> int:
    try:
        print(flash(args.pack, args.port, Path(args.firmware) if args.firmware else None))
    except (FlashError, OSError) as exc:
        print(f"camrec flash: {exc}", file=sys.stderr)
        return 2
    return 0
