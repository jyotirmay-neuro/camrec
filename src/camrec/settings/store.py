"""The user's settings file (`camrec.paths.settings_file()`): only values that differ from the schema defaults
are stored, under `values`, with a `schema_version`. Other top-level sections (`ui`, `migrated_from`,
`unmapped`, ...) are kept untouched.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from camrec import paths
from camrec.core.schemas import stamp
from camrec.core.util import atomic_write_json
from camrec.settings import schema


@dataclass
class Settings:
    values: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)     # other sections of the file, preserved as they are

    def get(self, name: str) -> Any:
        return self.values.get(name, schema.get(name).default)

    def set(self, name: str, value: Any, pin: bool = False) -> None:
        """Store a validated value. A value equal to the default is dropped unless `pin` (an explicit choice, e.g.
        imported from v5.4, that must survive a later change of the default)."""
        value = schema.validate(name, value)
        if value == schema.get(name).default and not pin:
            self.values.pop(name, None)
        else:
            self.values[name] = value


def load() -> Settings:
    path = paths.settings_file()
    if not path.exists():
        return Settings()
    data = json.loads(path.read_text(encoding="utf-8"))
    values = {}
    for name, value in (data.get("values") or {}).items():
        try:
            values[name] = schema.validate(name, value)
        except Exception:      # noqa: BLE001 - a bad or retired value falls back to its default
            continue
    extra = {k: v for k, v in data.items() if k not in ("values", "schema_version")}
    return Settings(values=values, extra=extra)


def save(settings: Settings) -> None:
    path = paths.settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, stamp({**settings.extra, "values": settings.values}))
