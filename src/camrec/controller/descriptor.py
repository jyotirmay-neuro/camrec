"""The camera descriptor a recording is made with (camera model library, plan §5.3, design §7).

At add_camera the library picks the descriptor (`camrec.models.match`); when the recording opens the camera,
the passive probe reads what the camera reports and compares it: on a conflict the camera wins for this
session and the conflict is recorded. The resolved descriptor (declared content plus a `[session]` table with
the match, levels, conflicts and probed values) is written as `camera_model.resolved.toml` next to the
recording; the summary keeps its id, revision, content hash and the session's levels.

Session levels: the stored level of the matched descriptor; a declared-only (L1) exact match whose probe found
no conflict is L2 for this session. Family globs stay "inferred" and unknown models "provisional".
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from camrec.drivers.base import DeviceInfo
from camrec.models import schema
from camrec.models.library import SOURCE_LABEL
from camrec.models.match import Match
from camrec.models.probe import find_conflicts, read_fields


def session_levels(m: Match, conflicts: list) -> tuple[str, str]:
    def promote(level: str) -> str:
        return "L2" if level == "L1" and m.kind == "exact" and not conflicts else level
    return promote(m.level_record), promote(m.level_sync)


def resolve(m: Match, info: DeviceInfo, handle) -> dict[str, Any]:
    """The resolved descriptor for this camera as a plain dict (written as camera_model.resolved.toml)."""
    d = m.descriptor
    fields = read_fields(handle, info)
    conflicts = find_conflicts(d, fields)
    level_record, level_sync = session_levels(m, conflicts)
    data = d.to_dict()
    data.setdefault("revision", d.revision)
    for c in conflicts:                         # the camera wins for this session
        if c.key == "sensor":
            schema.dotted_set(data, "sensor.width_px", fields["sensor.width_px"])
            schema.dotted_set(data, "sensor.height_px", fields["sensor.height_px"])
    data["session"] = {
        "serial": info.serial, "firmware": info.firmware, "route": info.route,
        "source": SOURCE_LABEL.get(d.source, d.source), "path": str(d.path or ""), "match_kind": m.kind,
        "explain": m.explain(), "content_hash": d.content_hash(),
        "level_record": level_record, "level_sync": level_sync,
        "conflicts": [{k: v for k, v in asdict(c).items() if v is not None} for c in conflicts],
        "probe": {k: v for k, v in fields.items() if v is not None},
    }
    return data


def summary_fields(desc: dict[str, Any]) -> dict[str, Any]:
    s = desc["session"]
    return {"id": desc["id"], "revision": int(desc.get("revision", 0) or 0), "content_hash": s["content_hash"],
            "level_record": s["level_record"], "level_sync": s["level_sync"]}


def to_toml(desc: dict[str, Any]) -> str:
    return schema.dumps(desc)
