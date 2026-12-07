"""Import the v5.4 settings file (`recorder_settings.json` next to v5.4's program) into camrec's settings.

The v5.4 file is never changed or moved: it is read, a copy is kept next to the new settings file
(`v5.4_recorder_settings.json`), and the new file records `migrated_from`. Duration mapping: v5.4's
"00:00:00" meant "no limit" -> free run; anything above 24 h -> free run with a warning (camrec's fixed
durations stop at 24:00:00).
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from camrec import paths
from camrec.errors import ProfileError
from camrec.settings import schema, store

# v5.4 key -> camrec setting name
VALUE_KEYS = {"exposure_us": "exposure_us", "gain_db": "gain_db", "fps": "fps", "binning": "binning",
              "binning_mode": "binning_mode", "roi": "roi", "chunk_minutes": "chunk_minutes", "codec": "codec",
              "encoder_choice": "encoder", "output_dir": "output_dir"}
UI_KEYS = ("record_name", "view", "show_clipped", "popout_open", "popout_geometry")
KEEP_AS_IS = ("encoder_speed",)          # the measured speed table, reused by the encoder choice


@dataclass
class ImportResult:
    duration: timedelta | None
    warnings: list[str] = field(default_factory=list)
    unmapped: list[str] = field(default_factory=list)


def _duration(old: Any, warnings: list[str]) -> timedelta | None:
    text = str(old or "05:00:00")
    try:
        h, m, s = (int(float(x)) for x in text.split(":"))
    except ValueError:
        warnings.append(f"max_duration {text!r} not understood; using the default 05:00:00")
        return schema.parse_duration(schema.get("duration").default)
    value = timedelta(hours=h, minutes=m, seconds=s)
    if value == timedelta(0):
        return None
    if value > schema.MAX_DURATION:
        warnings.append(f"max_duration {text} is above 24:00:00; imported as free run")
        return None
    return value


def import_v54_settings(old_path: Path | str) -> ImportResult:
    old_path = Path(old_path)
    raw = old_path.read_bytes()
    data = json.loads(raw.decode("utf-8"))
    warnings: list[str] = []
    settings = store.load()
    for old_key, name in VALUE_KEYS.items():
        if old_key not in data:
            continue
        value = data[old_key]
        if name == "binning" and isinstance(value, (list, tuple)):
            value = int(value[0])
        try:
            settings.set(name, value, pin=True)
        except ProfileError as exc:
            warnings.append(f"{old_key}: not imported ({exc})")
    if "ram_buffer" in data:
        try:
            mb = float(str(data["ram_buffer"]).strip() or 0)
            settings.set("ram_buffer_bytes", int(mb * 1024 * 1024), pin=True)
        except (ValueError, ProfileError) as exc:
            warnings.append(f"ram_buffer: not imported ({exc})")
    duration = _duration(data.get("max_duration"), warnings)
    settings.set("duration", schema.format_duration(duration), pin=True)

    known = set(VALUE_KEYS) | set(UI_KEYS) | set(KEEP_AS_IS) | {"ram_buffer", "max_duration"}
    unmapped = sorted(k for k in data if k not in known)
    settings.extra["ui"] = {k: data[k] for k in UI_KEYS if k in data}
    for k in KEEP_AS_IS:
        if k in data:
            settings.extra[k] = data[k]
    if unmapped:
        settings.extra["unmapped"] = {k: data[k] for k in unmapped}
    settings.extra["migrated_from"] = str(old_path)

    target = paths.settings_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(old_path, target.parent / "v5.4_recorder_settings.json")
    store.save(settings)
    return ImportResult(duration=duration, warnings=warnings, unmapped=unmapped)
