"""Verified recording offload command."""

from __future__ import annotations

import sys
from argparse import Namespace

from camrec.tools.offload import offload


def run(args: Namespace) -> int:
    try:
        target = offload(args.source, args.dest, delete_source=args.delete_source)
        print(f"verified copy: {target}")
        return 0
    except (OSError, ValueError) as exc:
        print(f"camrec offload: {exc}", file=sys.stderr)
        return 1
