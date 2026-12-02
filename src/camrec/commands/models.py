"""`camrec models ACTION [ARGS] [--json] [--scope record|sync]`: the camera model library.

- list                      every descriptor (built-in, lab, user) with its levels
- show ID|FILE              the resolved descriptor as TOML
- validate FILE...          exit 0 when no file has an error (warnings are printed)
- probe SERIAL              what the connected camera reports, and its conflicts with the matched descriptor
- qualify SERIAL            run the record battery R1-R8 (--scope sync: Task 13); stores the level when the
                            descriptor is in the user library
- export ID OUT.toml        write the resolved descriptor to a file
- import FILE               copy a descriptor file into the user library (validated first)
"""

from __future__ import annotations

import json
import sys
from argparse import Namespace
from pathlib import Path

from camrec.errors import CamrecError


def _need(args: Namespace, n: int, usage: str) -> list[str] | None:
    if len(args.args) < n:
        print(f"usage: camrec models {usage}", file=sys.stderr)
        return None
    return list(args.args)


def _list(args: Namespace) -> int:
    from camrec.models.library import SOURCE_LABEL, Library
    lib = Library()
    rows = []
    for d in lib.descriptors(include_abstract=True):
        rows.append({"id": d.id, "revision": d.revision, "source": SOURCE_LABEL.get(d.source, d.source),
                     "abstract": d.abstract, "level_record": d.level("record"), "level_sync": d.level("sync"),
                     "model": d.get("match.model") or d.get("match.model_glob"), "path": str(d.path)})
    if args.json:
        print(json.dumps(rows, indent=1))
    else:
        for r in rows:
            tag = " (abstract)" if r["abstract"] else ""
            print(f"{r['id']}{tag}  rev {r['revision']}  {r['source']}  record {r['level_record']}  "
                  f"sync {r['level_sync']}")
        for p, err in lib.load_errors:
            print(f"  ! {p}: {err}", file=sys.stderr)
    return 0


def _show(args: Namespace) -> int:
    from camrec.models import schema
    from camrec.models.library import load
    a = _need(args, 1, "show ID|FILE")
    if a is None:
        return 2
    d = load(a[0])
    print(json.dumps(d.to_dict(), indent=1, default=str) if args.json else schema.dumps(d.to_dict()))
    return 0


def _validate(args: Namespace) -> int:
    from camrec.models.library import validate
    a = _need(args, 1, "validate FILE...")
    if a is None:
        return 2
    bad = False
    report = {}
    for f in a:
        issues = validate(f)
        report[f] = [{"severity": i.severity, "key": i.key, "message": i.message} for i in issues]
        bad = bad or any(i.severity == "error" for i in issues)
        if not args.json:
            errs = sum(i.severity == "error" for i in issues)
            print(f"{f}: {'INVALID' if errs else 'ok'} ({errs} errors, {len(issues) - errs} warnings)")
            for i in issues:
                print(f"    {i}")
    if args.json:
        print(json.dumps(report, indent=1))
    return 1 if bad else 0


def _probe(args: Namespace) -> int:
    from camrec.models.probe import probe
    a = _need(args, 1, "probe SERIAL")
    if a is None:
        return 2
    res = probe(a[0])
    if args.json:
        print(json.dumps(res.to_dict(), indent=1, default=str))
        return 0
    print(f"{res.info.vendor} {res.info.model} (serial {res.serial}): {res.match.explain()}")
    for k, v in sorted(res.fields.items()):
        print(f"  {k} = {v}")
    for c in res.conflicts:
        print(f"  CONFLICT {c.key}: declared {c.declared}, camera {c.camera} ({c.resolution}) - {c.message}")
    for w in res.warnings:
        print(f"  warning: {w}")
    return 0


def _qualify(args: Namespace) -> int:
    from camrec.models.probe import find_device, full_env, match_device
    from camrec.models.qualify import qualify
    from camrec.models.userlib import UserLibrary
    a = _need(args, 1, "qualify SERIAL [--scope record|sync]")
    if a is None:
        return 2
    scope = args.scope or "record"

    def prompt(text: str) -> None:
        if sys.stdin.isatty():
            input(f"{text} Press Enter to continue. ")
    q = qualify(a[0], scope=scope, prompt=prompt if sys.stdin.isatty() else None, sync_device=args.sync_device)
    stored = ""
    info = find_device(a[0], full_env(None))
    d = match_device(info).descriptor
    if d.source == "user":
        UserLibrary().set_qualification(d.id, scope, q.level, q.record(info.firmware))
        stored = f"stored {q.level} in {d.path}"
    if args.json:
        print(json.dumps({**q.to_dict(), "stored": stored}, indent=1, default=str))
    else:
        for t, v in q.tests.items():
            detail = q.details.get(t, "")
            print(f"  {t}: {v}{'  - ' + detail if detail else ''}")
        note = stored or ("not stored: the descriptor is not in your library (add it with `camrec models "
                          "import` to keep a qualification)")
        print(f"{q.descriptor_id}: {scope} level {q.level}; {note}")
    return 0 if q.passed else 1


def _export(args: Namespace) -> int:
    from camrec.models import schema
    from camrec.models.library import load
    a = _need(args, 2, "export ID OUT.toml")
    if a is None:
        return 2
    schema.dump(load(a[0]).to_dict(), a[1])
    print(f"wrote {a[1]}")
    return 0


def _import(args: Namespace) -> int:
    from camrec.models import schema
    from camrec.models.library import validate
    from camrec.models.userlib import UserLibrary
    a = _need(args, 1, "import FILE")
    if a is None:
        return 2
    errors = [i for i in validate(a[0]) if i.severity == "error"]
    if errors:
        for i in errors:
            print(f"    {i}", file=sys.stderr)
        print(f"{a[0]}: not imported ({len(errors)} errors)", file=sys.stderr)
        return 1
    d = UserLibrary().add(schema.load_file(Path(a[0])))
    print(f"imported {d.id} into {d.path}")
    return 0


ACTIONS = {"list": _list, "show": _show, "validate": _validate, "probe": _probe, "qualify": _qualify,
           "export": _export, "import": _import}


def run(args: Namespace) -> int:
    try:
        return ACTIONS[args.action](args)
    except (CamrecError, KeyError, ValueError) as exc:
        print(f"camrec models {args.action}: {exc}", file=sys.stderr)
        return 2
