"""Collect installed wheel licence files for review of a portable bundle.

This is an inventory, not a legal conclusion. Missing PEP 639 metadata and the
CPython/Qt source obligations remain explicit review items.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from importlib import metadata
from pathlib import Path

# These exact releases use pre-PEP-639 metadata. Their legacy License fields and
# shipped notices were checked against the corresponding upstream releases.
LEGACY = {
    ("imageio-ffmpeg", "0.8.2"): ("BSD-2-Clause", "BSD-2-Clause", "https://github.com/imageio/imageio-ffmpeg"),
    ("opencv-python-headless", "5.1.0.95"): ("Apache-2.0", "Apache 2.0", "https://github.com/opencv/opencv-python"),
    ("psutil", "7.2.2"): ("BSD-3-Clause", "BSD-3-Clause", "https://github.com/giampaolo/psutil"),
    ("pyserial", "3.5"): ("BSD-3-Clause", "BSD", "https://github.com/pyserial/pyserial/blob/v3.5/LICENSE.txt"),
}
PYSERIAL_NOTICE_SHA256 = "f91cb9813de6a5b142b8f7f2dede630b5134160aedaeaf55f4d6a7e2593ca3f3"
NOTICE_NAMES = ("LICENSE", "LICENSE.txt", "LICENSE-3RD-PARTY.txt", "COPYING", "NOTICE")


def _copy_notice(source: Path, target: Path, site: Path, found: list[str], relative: Path) -> None:
    if not source.is_file() or not source.resolve().is_relative_to(site):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    label = relative.as_posix()
    if label not in found:
        found.append(label)


def collect(site: Path, destination: Path) -> dict:
    site = site.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    rows = []
    review = []
    for dist in sorted(metadata.distributions(path=[str(site)]), key=lambda d: d.metadata.get("Name", "").lower()):
        name = dist.metadata.get("Name", "unknown")
        version = dist.version
        expression = dist.metadata.get("License-Expression")
        provenance = "PEP 639 metadata" if expression else None
        legacy = LEGACY.get((name.lower(), version))
        if not expression and legacy and dist.metadata.get("License", "").strip() == legacy[1]:
            expression, provenance = legacy[0], legacy[2]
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
            _copy_notice(source, folder / relative, site, found, relative)
        if legacy:
            for notice in NOTICE_NAMES:
                for source in (info / "licenses" / notice, info / notice, site / name.replace("-", "_") / notice):
                    if source.is_file():
                        _copy_notice(source, folder / notice, site, found, Path(notice))
                        break
        if (name.lower(), version) == ("pyserial", "3.5") and expression:
            source = Path(__file__).resolve().parents[1] / "licenses" / "pyserial-3.5-LICENSE.txt"
            canonical = source.read_bytes().replace(b"\r\n", b"\n") if source.is_file() else b""
            if hashlib.sha256(canonical).hexdigest() == PYSERIAL_NOTICE_SHA256:
                folder.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, folder / "LICENSE.txt")
                found.append("LICENSE.txt")
            else:
                review.append("pyserial 3.5: pinned upstream licence notice is missing or changed")
        if (name.lower().startswith(("pyside6", "shiboken6")) and version == "6.12.1"
                and expression and "LGPL-3.0-only" in expression):
            for notice in ("LGPL-3.0.txt", "GPL-3.0.txt"):
                source = Path(__file__).resolve().parents[1] / "licenses" / notice
                if source.is_file():
                    folder.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, folder / notice)
                    found.append(notice)
        if not expression:
            review.append(f"{name} {version}: licence expression is unverified")
        if not found:
            review.append(f"{name} {version}: no copied licence notice")
        rows.append({"name": name, "version": version, "license_expression": expression,
                     "license_files": found, "license_provenance": provenance})
    licence_sources = Path(__file__).resolve().parents[1] / "licenses"
    for name in ("LGPL-3.0.txt", "GPL-3.0.txt", "OpenSSL-3.5.5-LICENSE.txt",
                 "libffi-LICENSE.txt"):
        source = licence_sources / name
        if source.is_file():
            shutil.copyfile(source, destination / name)
        else:
            review.append(f"bundled notice is missing: {name}")
    runtime = destination.parent / "runtime"
    if (runtime / "LICENSE.txt").is_file():
        shutil.copyfile(runtime / "LICENSE.txt", destination / "CPYTHON-LICENSE.txt")
    else:
        review.append("CPython runtime licence is missing")
    tk_terms = runtime / "tcl" / "tk8.6" / "license.terms"
    if tk_terms.is_file():
        shutil.copyfile(tk_terms, destination / "TCL-TK-LICENSE.txt")
    native = []
    if runtime.is_dir():
        for source in sorted(runtime.rglob("*")):
            if source.is_file() and (source.suffix.lower() in (".dll", ".pyd", ".exe", ".so", ".dylib")
                                     or ".so." in source.name):
                native.append({"path": source.relative_to(runtime).as_posix(),
                               "sha256": hashlib.sha256(source.read_bytes()).hexdigest()})
    (destination / "native_binary_inventory.json").write_text(
        json.dumps({"files": native, "notes": {
            "CPython": "CPYTHON-LICENSE.txt; includes the Microsoft runtime notice",
            "OpenSSL 3.5.5": "OpenSSL-3.5.5-LICENSE.txt",
            "libffi": "libffi-LICENSE.txt; bundled DLL version needs human confirmation",
            "Tcl/Tk": "TCL-TK-LICENSE.txt when present",
            "SQLite": "https://www.sqlite.org/copyright.html",
            "Qt/PySide6": "LGPL-3.0.txt and GPL-3.0.txt; corresponding source or offer required",
        }}, indent=2) + "\n", encoding="utf-8")
    report = {"packages": rows, "review_required": review}
    (destination / "inventory.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (destination / "README.txt").write_text(
        "Third-party notices for this camrec build.\n"
        "inventory.json lists the Python distributions and their copied notices.\n"
        "native_binary_inventory.json lists bundled executable files and checksums.\n"
        "This application uses Qt/PySide6 under the LGPL option. Read LGPL-3.0.txt,\n"
        "GPL-3.0.txt and the Qt source/replacement information supplied here.\n"
        "The camera SDKs and FFmpeg executable are installed separately.\n",
        encoding="utf-8")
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
