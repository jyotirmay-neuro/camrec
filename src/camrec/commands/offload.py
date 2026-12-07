"""Copy a complete session to another volume, verify every byte, then check the copy."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from argparse import Namespace
from pathlib import Path

from camrec.commands.check import NA, PASS, check_recording
from camrec.controller.recovery import discover, is_live


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def offload(source: Path, destination: Path, *, delete_source: bool = False) -> Path:
    source = source.resolve(strict=True)
    destination = destination.resolve()
    if not source.is_dir():
        raise ValueError("source must be a session or recording folder")
    target = destination / source.name
    if source == destination or source in destination.parents or target == source or target in source.parents:
        raise ValueError("destination must be outside the source tree")
    if target.exists():
        raise FileExistsError(f"destination already exists: {target}")
    roots = discover(source)
    if not roots:
        raise ValueError("source contains no recordings")
    live = [root for root in roots if is_live(root)]
    if live:
        raise ValueError(f"recording is still live: {live[0]}")
    files = sorted(path for path in source.rglob("*") if path.is_file())
    if any(path.is_symlink() for path in source.rglob("*")):
        raise ValueError("source contains a symlink; offload requires ordinary files")
    manifest = {str(path.relative_to(source)).replace("\\", "/"): _hash(path) for path in files}
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target)
    try:
        for relative, expected in manifest.items():
            copied = target / relative
            if not copied.is_file() or _hash(copied) != expected:
                raise OSError(f"copied file failed SHA-256 verification: {relative}")
        copied_roots = discover(target)
        checks = [check_recording(root) for root in copied_roots]
        if len(checks) != len(roots) or any(value not in (PASS, NA) for row in checks
                                              for value in row["verdicts"].values()):
            raise ValueError("destination check failed; source retained")
        report = {"schema_version": 1, "source": str(source), "files": manifest,
                  "recordings_checked": len(checks), "verified": True}
        (target / "offload_manifest.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        (source / "offloaded_verified.json").write_text(
            json.dumps({"destination": str(target), "manifest": "offload_manifest.json"}, indent=2) + "\n",
            encoding="utf-8")
        if delete_source:
            shutil.rmtree(source)
        return target
    except Exception:
        # Keep the failed copy for forensic inspection; it is never marked verified.
        raise


def run(args: Namespace) -> int:
    try:
        target = offload(Path(args.source), Path(args.dest), delete_source=args.delete_source)
    except (OSError, ValueError) as exc:
        print(f"camrec offload: {exc}", file=sys.stderr)
        return 1
    print(f"verified offload: {target}")
    return 0
