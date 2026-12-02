"""Recording results and the contract form of recording_summary.json (ACCEPTANCE_CONTRACT §4).

The RAW writer writes v5.4's summary keys when a recording ends and merges in the Controller's fields
(`Recording.summary_fields`). The join then adds v5.4's `joined` block. `finalize_summary(root)` turns that
into the contract form (joined {path, verified, mixed_encoders}, timing {nominal_fps, measured_fps, cfr_ok})
while keeping every v5.4 key the join and recovery still read. It also completes a recording that never
wrote a summary (crash, power cut), from the session.json written when it started. Idempotent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from camrec import __version__
from camrec.core.schemas import stamp
from camrec.core.util import atomic_write_json, read_json

LOSS_CAUSES = ("missed_trigger", "transport", "host", "camera", "shutdown", "disk_full")
STOP_REASONS = ("duration_reached", "user", "disk_reserve", "shutdown", "camera_lost", "error", "ttl", "schedule")


@dataclass
class RecordingResult:
    path: Path
    summary: dict[str, Any]
    stop_reason: str
    events: list[str] = field(default_factory=list)


def empty_losses() -> dict[str, int]:
    return dict.fromkeys(LOSS_CAUSES, 0)


def is_camrec_recording(root: Path) -> bool:
    """True for folders camrec made (session.json carries app_version); False for v5.4 folders."""
    sess = read_json(Path(root) / "session.json") or {}
    return "app_version" in sess


def _contract_joined(root: Path, joined: dict[str, Any] | None) -> dict[str, Any]:
    joined = dict(joined or {})
    f = joined.get("file")
    path = Path(root) / f if f else None
    verified = bool(f and path.exists())
    joined.update(path=str(path) if verified else None, verified=verified,
                  mixed_encoders=bool(joined.get("mixed_encoders", False)))
    return joined


def finalize_summary(root: Path) -> dict[str, Any] | None:
    """Bring a camrec recording's summary into the contract form. Returns it (None for v5.4 folders)."""
    root = Path(root)
    if not is_camrec_recording(root):
        return None
    sess = read_json(root / "session.json") or {}
    summary = read_json(root / "recording_summary.json") or {}
    joined = _contract_joined(root, summary.get("joined"))
    # A recording that never wrote its own summary ended without a clean stop (crash, power cut, kill).
    crashed = "frames" not in summary
    fps = float(summary.get("fps") or (sess.get("recording") or {}).get("fps") or joined.get("fps") or 0) or None
    out = dict(summary)
    out.setdefault("app_version", sess.get("app_version", __version__))
    cam = sess.get("camera") or {}
    out.setdefault("camera", {k: cam.get(k, "") for k in ("vendor", "model", "serial")})
    out.setdefault("descriptor", sess.get("descriptor") or {})
    out.setdefault("duration", sess.get("duration") or {"mode": "free", "seconds": None})
    eb = sess.get("encoder_binding") or {}
    out.setdefault("encoder", {"name": eb.get("encoder"), "preset": eb.get("preset"), "crf": eb.get("crf"),
                               "ffmpeg_version": eb.get("ffmpeg_version")})
    out.setdefault("ram_pool", sess.get("ram_pool") or {"bytes": 0, "lock": "unlocked"})
    if crashed:
        recorded = int(joined.get("frames") or 0)
        missing = int(joined.get("frames_missing") or 0)
        losses = empty_losses()
        losses["transport"] = missing          # cause unknown after a crash: counted, never hidden
        out["stop_reason"] = "error"
        out["frames"] = {"recorded": recorded, "missing": missing, "lost_by_cause": losses}
        out.setdefault("audits", {"ran": [], "not_run": {}})
        out["audits"].setdefault("not_run", {})["loss_causes"] = (
            "the recording ended without a clean stop (crash or power cut); frames missing in the metadata "
            "are counted, their cause is unknown")
        out["note"] = summary.get("note") or "recovered: the recording ended without a clean stop"
    out.setdefault("audits", {"ran": [], "not_run": {}})
    if out.get("stop_reason") not in STOP_REASONS:
        out["stop_reason"] = "error"
    measured = joined.get("measured_fps")
    cfr = joined.get("constant_rate")
    out["timing"] = {"nominal_fps": fps or 0.0, "measured_fps": measured,
                     "cfr_ok": bool(cfr) if cfr is not None else False}
    out["joined"] = joined
    out = stamp(out)
    atomic_write_json(root / "recording_summary.json", out)
    return out
