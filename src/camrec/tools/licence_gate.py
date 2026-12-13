"""Fail closed on prohibited or unknown packages in a portable build."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

APPROVED_NAMES = frozenset({
    "attrs", "imageio-ffmpeg", "jsonschema", "jsonschema-specifications", "numpy",
    "opencv-python-headless", "pillow", "platformdirs", "psutil", "pyserial",
    "pyside6-essentials", "referencing", "rpds-py", "shiboken6", "tomlkit",
    "typing-extensions",
})
PROHIBITED_NAMES = frozenset({"pypylon", "pyspin", "spinnaker-python"})


@dataclass(frozen=True)
class GateResult:
    ok: bool
    message: str


def _prohibited(expression: str) -> bool:
    value = expression.upper()
    return bool(re.search(r"(?<!L)\b(?:A?GPL)(?:-|\b)|NONCOMMERCIAL", value))


def scan(dist_infos: list[Path]) -> GateResult:
    problems = []
    for info in dist_infos:
        meta = info / "METADATA"
        if not meta.is_file():
            problems.append(f"{info.name}: missing METADATA")
            continue
        text = meta.read_text(encoding="utf-8")
        name = re.search(r"^Name:\s*(.+)$", text, re.MULTILINE)
        expression = re.search(r"^License-Expression:\s*(.+)$", text, re.MULTILINE)
        package = name.group(1).strip() if name else info.name
        if package.lower().replace("_", "-") in PROHIBITED_NAMES:
            problems.append(f"{package}: camera SDK cannot be bundled")
        if expression is None:
            problems.append(f"{package}: licence expression needs review")
        elif _prohibited(expression.group(1)):
            problems.append(f"{package}: prohibited licence {expression.group(1)}")
    return GateResult(not problems, "; ".join(problems) if problems else "Package metadata passed")


def scan_lockfile(path: Path) -> GateResult:
    if not path.is_file():
        return GateResult(False, f"Missing lockfile: {path}")
    names = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)==([^\s;]+)(?:\s*;.*)?", line)
        if not match:
            return GateResult(False, f"Unpinned or unsupported requirement: {line}")
        names.add(match.group(1).lower().replace("_", "-"))
    unknown = names - APPROVED_NAMES
    if not names or unknown:
        return GateResult(False, "Review lockfile packages: " + ", ".join(sorted(unknown or {"empty lockfile"})))
    return GateResult(True, "Known package set; inspect exact wheel metadata and bundled libraries before release")
