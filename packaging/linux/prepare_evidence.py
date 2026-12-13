"""Bind the approved v0.1 Linux package set to this exact staged bundle."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(bundle: Path) -> None:
    repo = Path(__file__).resolve().parents[2]
    notices = bundle / "THIRD_PARTY_LICENSES"
    inventory_path = notices / "inventory.json"
    native_path = notices / "native_binary_inventory.json"
    cpython_path = notices / "CPYTHON-LICENSE.txt"
    data = json.loads(inventory_path.read_text(encoding="utf-8"))
    actual = sorted([row["name"], row["version"], row["license_expression"]]
                    for row in data["packages"])
    expected = sorted(json.loads((repo / "packaging/linux/reviewed_packages_v0.1.json")
                                 .read_text(encoding="utf-8")))
    if actual != expected or data["review_required"]:
        raise ValueError("Linux package inventory differs from the reviewed v0.1 set")
    if not cpython_path.is_file() or not native_path.is_file():
        raise ValueError("CPython or native binary evidence is missing")
    source_offer = repo / "packaging/licenses/QT_SOURCE_OFFER.txt"
    qt_path = notices / "QT_SOURCE_OFFER.txt"
    shutil.copyfile(source_offer, qt_path)
    decision = json.loads((repo / "packaging/licenses/v0.1-review.json")
                          .read_text(encoding="utf-8"))
    if (decision.get("approved") is not True or decision.get("reviewer") != "jyotirmay-neuro"
            or decision.get("scope") != "camrec v0.1 binary packages and QT_SOURCE_OFFER.txt"):
        raise ValueError("v0.1 maintainer review is missing")
    decision.update({
        "inventory_sha256": digest(inventory_path),
        "native_sha256": digest(native_path),
        "qt_sha256": digest(qt_path),
    })
    (notices / "approval.json").write_text(json.dumps(decision, indent=2) + "\n", encoding="utf-8")
    evidence = {
        "cpython_notices": "THIRD_PARTY_LICENSES/CPYTHON-LICENSE.txt",
        "native_library_notices": "THIRD_PARTY_LICENSES/native_binary_inventory.json",
        "qt_source_or_offer": "THIRD_PARTY_LICENSES/QT_SOURCE_OFFER.txt",
        "licence_review_approved": "THIRD_PARTY_LICENSES/approval.json",
    }
    (notices / "distribution_evidence.json").write_text(
        json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())
