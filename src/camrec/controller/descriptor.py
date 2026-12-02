"""The camera descriptor a recording is made with (camera model library, plan §5.3).

Phase 1 Task 8 builds the real library (schema camdesc/1, matching, probe, qualification). Until then every
camera gets a minimal resolved descriptor taken from what the driver reports, honestly marked
`provisional`: the id, revision, content hash and levels the recording metadata needs are all real, and the
resolved TOML written next to the recording says where each value came from.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import tomlkit

from camrec.drivers.base import Capabilities, DeviceInfo

BUILTIN_MODELS = {("basler", "a2A2048-114umBAS")}       # the descriptor that ships from Phase 1 (Task 8)


def resolve(info: DeviceInfo, caps: Capabilities) -> dict[str, Any]:
    """The resolved descriptor for this camera as a plain dict (written as camera_model.resolved.toml)."""
    builtin = (info.vendor, info.model) in BUILTIN_MODELS
    body = {
        "id": f"{info.vendor}/{info.model}",
        "match": {"vendor": info.vendor, "model": info.model, "interface": info.interface},
        "sensor": {"width_px": caps.width_max, "height_px": caps.height_max,
                   "pixel_formats": list(caps.pixel_formats)},
        "timing": {"tick_hz": caps.tick_hz, "fps_max": caps.fps_max},
        "io": {"line_names": list(caps.lines), "trigger": caps.trigger},
        "metadata": {"chunk_fields": sorted(m.value for m in caps.metadata)},
    }
    content_hash = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {
        **body,
        "revision": 1 if builtin else 0,
        "content_hash": content_hash,
        "level_record": "provisional",
        "level_sync": "provisional",
        "meta": {"source": "builtin" if builtin else "driver",
                 "note": "Phase 1 Task 6 placeholder: values read from the driver, not from the qualified "
                         "model library (Task 8). Not qualified for synced recording."},
    }


def summary_fields(desc: dict[str, Any]) -> dict[str, Any]:
    return {k: desc[k] for k in ("id", "revision", "content_hash", "level_record", "level_sync")}


def to_toml(desc: dict[str, Any]) -> str:
    def clean(v):
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items() if x is not None}
        if isinstance(v, list):
            return [clean(x) for x in v if x is not None]
        return v
    return tomlkit.dumps(clean(desc))
