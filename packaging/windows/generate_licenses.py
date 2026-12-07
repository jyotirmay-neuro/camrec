"""Collect installed wheel licence files for review of a portable bundle.

This is an inventory, not a legal conclusion. Missing PEP 639 metadata and the
CPython/Qt source obligations remain explicit review items.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
from importlib import metadata
from pathlib import Path


def collect(site: Path, destination: Path) -> dict:
    site = site.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    rows = []
    review = ["CPython runtime and bundled native libraries: collect PSF and component notices",
              "Qt/PySide6: attach exact source or approved written offer and review LGPL terms"]
    for dist in sorted(metadata.distributions(path=[str(site)]), key=lambda d: d.metadata.get("Name", "").lower()):
        name = dist.metadata.get("Name", "unknown")
        version = dist.version
        expression = dist.metadata.get("License-Expression")
        declared = dist.metadata.get_all("License-File") or []
        info = Path(dist._path).resolve()  # importlib.metadata's filesystem-backed wheel location
        folder = destination / re.sub(r"[^A-Za-z0-9_.-]", "_", f"{name}-{version}")
        found = []
        for raw in declared:
            relative = Path(raw)
            if relative.is_absolute() or ".." in relative.parts:
                review.append(f"{name} {version}: unsafe License-File path {raw!r}")
                continue
            candidates = (info / "licenses" / relative, info / relative, site / relative)
            source = next((item for item in candidates if item.is_file() and item.resolve().is_relative_to(site)),
                          None)
            if source is None:
                review.append(f"{name} {version}: declared licence file missing: {raw}")
                continue
            target = folder / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            found.append(str(relative).replace("\\", "/"))
        if not expression:
            review.append(f"{name} {version}: no PEP 639 License-Expression")
        if not declared or not found:
            review.append(f"{name} {version}: no copied PEP 639 licence file")
        rows.append({"name": name, "version": version, "license_expression": expression,
                     "license_files": found})
    report = {"packages": rows, "review_required": review}
    (destination / "inventory.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (destination / "README.txt").write_text(
        "Draft licence inventory from the installed portable runtime.\n"
        "Review inventory.json and every bundled native library before public distribution.\n"
        "This folder does not satisfy the release gate by itself.\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    report = collect(args.site, args.destination)
    print(f"Collected {len(report['packages'])} distributions; "
          f"{len(report['review_required'])} review items remain")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
