"""Versioned JSON files (plan §11): every JSON camrec writes carries `schema_version`; files without it are
v5.4 files and are read as version "0.x" through this module's legacy path.

`stamp(data)` adds the current version; `read_versioned(path)` returns (version, data) and refuses a file
from a newer major version ("update camrec"); `load_schema(name)` returns a shipped JSON Schema.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"
LEGACY_VERSION = "0.x"
SUPPORTED_MAJOR = 1


class UnsupportedSchema(Exception):
    """The file was written by a newer camrec (higher major schema version)."""


@dataclass(frozen=True)
class Versioned:
    version: str
    data: dict[str, Any]

    @property
    def is_legacy(self) -> bool:
        return self.version == LEGACY_VERSION


def stamp(data: dict[str, Any]) -> dict[str, Any]:
    """A copy of `data` with `schema_version` as the first key (an existing version is kept)."""
    out = {"schema_version": data.get("schema_version", SCHEMA_VERSION)}
    out.update({k: v for k, v in data.items() if k != "schema_version"})
    return out


def major(version: str) -> int | None:
    head = str(version).split(".", 1)[0]
    return int(head) if head.isdigit() else None


def read_versioned(path: Path | str) -> Versioned:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    version = data.get("schema_version")
    if version is None:
        return Versioned(LEGACY_VERSION, data)
    m = major(version)
    if m is not None and m > SUPPORTED_MAJOR:
        raise UnsupportedSchema(f"{path} uses schema {version}; this camrec reads up to {SUPPORTED_MAJOR}.x. "
                                "Update camrec to read it.")
    return Versioned(str(version), data)


def load_schema(name: str) -> dict[str, Any]:
    text = resources.files("camrec").joinpath(f"resources/schemas/{name}.schema.json").read_text(encoding="utf-8")
    return json.loads(text)
