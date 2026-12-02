"""`camrec settings --list [--json]`: every setting with its type, unit, default, range and help."""

from __future__ import annotations

import json
from argparse import Namespace

from camrec.settings import schema


def _fmt(value) -> str:
    return "" if value is None or value == "" else str(value)


def run(args: Namespace) -> int:
    if not args.list:
        print("camrec settings: use --list (changing settings from the command line arrives with the GUI tasks)")
        return 2
    rows = [s.to_dict() for s in schema.SETTINGS]
    if args.json:
        print(json.dumps(rows, indent=1))
        return 0
    for scope in ("camera", "session", "app"):
        print(f"[{scope}]")
        for r in (r for r in rows if r["scope"] == scope):
            rng = f"{_fmt(r['min'])}..{_fmt(r['max'])}" if r["min"] is not None or r["max"] is not None else ""
            if r["choices"]:
                rng = "|".join(map(str, r["choices"]))
            unit = f" {r['unit']}" if r["unit"] else ""
            flag = " (advanced)" if r["advanced"] else ""
            print(f"  {r['name']:<24} {r['type']:<8} default={_fmt(r['default'])}{unit}  {rng}{flag}")
            print(f"      {r['help']}")
    return 0
