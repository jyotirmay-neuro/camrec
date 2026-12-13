"""Fail-closed gate for publishing a portable bundle or Setup.exe outside the lab."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

REQUIRED_EVIDENCE = ("cpython_notices", "native_library_notices", "qt_source_or_offer",
                     "licence_review_approved")
PROHIBITED_PARTS = ("pypylon", "pyspin", "spinnaker")


def check(bundle: Path) -> list[str]:
    bundle = bundle.resolve()
    problems = []
    inventory = bundle / "THIRD_PARTY_LICENSES" / "inventory.json"
    if not inventory.is_file():
        return ["third-party licence inventory is missing"]
    try:
        data = json.loads(inventory.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        return [f"third-party licence inventory is unreadable: {exc}"]
    if not data.get("packages"):
        problems.append("third-party licence inventory has no packages")
    problems += [f"licence review: {item}" for item in data.get("review_required", [])]
    for row in data.get("packages", []):
        name = str(row.get("name", "")).lower()
        if any(name.startswith(part) for part in PROHIBITED_PARTS):
            problems.append(f"proprietary camera SDK is bundled: {name}")
        expression = str(row.get("license_expression") or "").upper()
        if not expression or not row.get("license_files"):
            problems.append(f"licence metadata or copied notice is missing: {name}")
        if re.search(r"(?<!L)\b(?:A?GPL)(?:-|\b)", expression) or "NONCOMMERCIAL" in expression:
            problems.append(f"licence expression needs review: {name}: {expression}")
    sites = [bundle / "runtime" / "Lib" / "site-packages",
             *bundle.glob("runtime/lib/python*/site-packages")]
    if any((site / "imageio_ffmpeg" / "binaries").exists() for site in sites):
        problems.append("bundled ffmpeg executable must be removed or have complete source evidence")
    for item in bundle.rglob("*.cti"):
        problems.append(f"GenTL producer is bundled: {item.relative_to(bundle)}")
    evidence = bundle / "THIRD_PARTY_LICENSES" / "distribution_evidence.json"
    if not evidence.is_file():
        problems.append("distribution_evidence.json is missing (CPython, native, Qt and review evidence)")
    else:
        try:
            approved = json.loads(evidence.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            problems.append(f"distribution evidence is unreadable: {exc}")
        else:
            for key in REQUIRED_EVIDENCE:
                entry = approved.get(key)
                path = (bundle / entry).resolve() if isinstance(entry, str) and entry.strip() else None
                if path is None or not path.is_relative_to(bundle) or not path.is_file():
                    problems.append(f"distribution evidence {key} must name a file in the bundle")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    problems = check(args.bundle)
    for item in problems:
        print(f"distribution blocked: {item}")
    if not problems:
        print("distribution evidence present; perform final human licence review before publication")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
