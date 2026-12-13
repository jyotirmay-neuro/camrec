"""Copy, hash, check, and optionally remove verified source recordings."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

from camrec.commands.check import check_recording
from camrec.controller.recovery import discover


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _files(root: Path) -> list[Path]:
    found = []
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"offload refuses symbolic link {path}")
        if path.is_file():
            found.append(path)
    return sorted(found)


def offload(source: str | Path, destination: str | Path, *, delete_source: bool = False) -> Path:
    source = Path(source).resolve()
    destination = Path(destination).resolve()
    if not source.is_dir():
        raise ValueError(f"source folder {source} does not exist")
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError("source and destination folders must be separate")
    recordings = discover(source)
    if not recordings:
        raise ValueError("source has no camrec recordings")
    for root in recordings:
        verdict = check_recording(root)
        if any(value not in ("pass", "not_applicable") for value in verdict["verdicts"].values()):
            raise ValueError(f"{root}: recording is not fully checked: {verdict['problems']}")
    target = destination / source.name
    if target.resolve() == source or source in target.resolve().parents:
        raise ValueError("destination overlaps source")
    destination.mkdir(parents=True, exist_ok=True)
    manifest_rows = []
    source_files = _files(source)
    for original in source_files:
        relative = original.relative_to(source)
        copied = target / relative
        copied.parent.mkdir(parents=True, exist_ok=True)
        before = _hash(original)
        if not copied.exists() or _hash(copied) != before:
            temp = copied.with_name(copied.name + ".camrec-copying")
            try:
                shutil.copy2(original, temp)
                if _hash(temp) != before or _hash(original) != before:
                    raise OSError(f"{relative}: source changed or copy hash differed")
                os.replace(temp, copied)
            finally:
                temp.unlink(missing_ok=True)
        if _hash(copied) != before:
            raise OSError(f"{relative}: destination hash differs")
        manifest_rows.append(f"{before}  {relative.as_posix()}")
    for root in recordings:
        copied_root = target / root.relative_to(source) if root != source else target
        verdict = check_recording(copied_root)
        if any(value not in ("pass", "not_applicable") for value in verdict["verdicts"].values()):
            raise ValueError(f"{copied_root}: copied recording did not pass checks: {verdict['problems']}")
    manifest = target / "offload_manifest.sha256"
    temp_manifest = manifest.with_suffix(".sha256.tmp")
    temp_manifest.write_text("\n".join(manifest_rows) + "\n", encoding="utf-8", newline="\n")
    os.replace(temp_manifest, manifest)
    if delete_source:
        for root in recordings:
            resolved = root.resolve()
            if resolved != source and source not in resolved.parents:
                raise ValueError(f"recording {root} left the source folder")
            shutil.rmtree(resolved)
    return target
