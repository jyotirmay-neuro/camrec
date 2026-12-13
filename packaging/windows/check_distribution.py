"""Fail-closed gate for publishing a portable bundle or Setup.exe outside the lab."""

from __future__ import annotations

import argparse
import hashlib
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
        folder = bundle / "THIRD_PARTY_LICENSES" / re.sub(
            r"[^A-Za-z0-9_.-]", "_", f"{row.get('name', '')}-{row.get('version', '')}")
        for notice in row.get("license_files", []):
            path = (folder / str(notice)).resolve()
            if not path.is_relative_to(folder.resolve()) or not path.is_file():
                problems.append(f"copied licence notice is missing: {name}: {notice}")
        # Qt wheels offer LGPL as an alternative to GPL. The Qt source/offer
        # evidence remains mandatory below; a GPL-only dependency still blocks.
        alternatives = [part.strip() for part in re.split(r"\s+OR\s+", expression)]
        gpl_only = bool(alternatives) and all(
            re.search(r"(?<!L)\b(?:A?GPL)(?:-|\b)", part) for part in alternatives)
        if gpl_only or "NONCOMMERCIAL" in expression:
            problems.append(f"licence expression needs review: {name}: {expression}")
        if name.startswith(("pyside6", "shiboken6")):
            if row.get("version") != "6.12.1":
                problems.append(f"Qt source offer does not cover {name} {row.get('version')}")
            for notice in ("LGPL-3.0.txt", "GPL-3.0.txt"):
                if not (bundle / "THIRD_PARTY_LICENSES" / notice).is_file():
                    problems.append(f"Qt licence text is missing: {notice}")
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
            paths = {}
            for key in REQUIRED_EVIDENCE:
                entry = approved.get(key)
                path = (bundle / entry).resolve() if isinstance(entry, str) and entry.strip() else None
                if path is None or not path.is_relative_to(bundle) or not path.is_file():
                    problems.append(f"distribution evidence {key} must name a file in the bundle")
                else:
                    paths[key] = path
            approval = paths.get("licence_review_approved")
            native_notice = paths.get("native_library_notices")
            if native_notice:
                try:
                    manifest = json.loads(native_notice.read_text(encoding="utf-8"))
                    if not isinstance(manifest.get("files"), list):
                        raise ValueError("native inventory has no file list")
                    runtime = bundle / "runtime"
                    for item in manifest["files"]:
                        binary = (runtime / item["path"]).resolve()
                        if (not binary.is_relative_to(runtime.resolve()) or not binary.is_file()
                                or hashlib.sha256(binary.read_bytes()).hexdigest() != item["sha256"]):
                            problems.append(f"native binary changed since review: {item['path']}")
                except (ValueError, OSError, KeyError, TypeError) as exc:
                    problems.append(f"native binary inventory is invalid: {exc}")
            if approval:
                try:
                    review = json.loads(approval.read_text(encoding="utf-8"))
                    hashes = {
                        "inventory_sha256": hashlib.sha256(inventory.read_bytes()).hexdigest(),
                        "native_sha256": hashlib.sha256(paths["native_library_notices"].read_bytes()).hexdigest(),
                        "qt_sha256": hashlib.sha256(paths["qt_source_or_offer"].read_bytes()).hexdigest(),
                    }
                    if (review.get("approved") is not True or not review.get("reviewer")
                            or not review.get("date") or any(review.get(k) != v for k, v in hashes.items())):
                        problems.append("licence review approval is incomplete or does not match this bundle")
                except (ValueError, OSError, KeyError) as exc:
                    problems.append(f"licence review approval is unreadable or incomplete: {exc}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    problems = check(args.bundle)
    for item in problems:
        print(f"distribution blocked: {item}")
    if not problems:
        print("distribution evidence and matching human licence review are present")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
