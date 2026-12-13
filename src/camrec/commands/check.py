"""`camrec check PATH [--json]`: verdicts for one recording, a session, or a folder of them.

Verdicts per recording (each pass | fail | not_countable | not_applicable):

- COMPLETE: the joined video exists and was verified frame by frame, no RAW is left, no frame is missing
  (every loss counted by cause), and every JSON file validates against its shipped schema.
- TIMING:   the frame times are a constant-rate grid by the camera's clock (timing report `cfr_ok`).
- SYNCED:   synced groups only; not_applicable for independent cameras.

v5.4 recordings are checked from their own files (summary, timing report). Exit 0 only when every verdict is
pass or not_applicable.
"""

from __future__ import annotations

import json
import sys
from argparse import Namespace
from pathlib import Path, PureWindowsPath
from typing import Any

PASS, FAIL, NOT_COUNTABLE, NA = "pass", "fail", "not_countable", "not_applicable"
SCHEMAS = {"recording_summary.json": "recording_summary", "session.json": "session"}


def _schema_errors(root: Path) -> list[str]:
    import jsonschema

    from camrec.core.schemas import load_schema
    errors = []
    for fname, schema_name in SCHEMAS.items():
        p = root / fname
        if not p.exists():
            errors.append(f"{fname} missing")
            continue
        try:
            jsonschema.validate(json.loads(p.read_text(encoding="utf-8")), load_schema(schema_name))
        except (jsonschema.ValidationError, ValueError) as exc:
            errors.append(f"{fname}: {getattr(exc, 'message', exc)}")
    group = root.parent / "session_group.json"
    if group.exists():
        try:
            jsonschema.validate(json.loads(group.read_text(encoding="utf-8")), load_schema("session_group"))
        except (jsonschema.ValidationError, ValueError) as exc:
            errors.append(f"session_group.json: {getattr(exc, 'message', exc)}")
    return errors


def check_recording(root: Path) -> dict[str, Any]:
    from camrec.controller.recovery import is_live, pending_raw
    from camrec.controller.results import is_camrec_recording
    from camrec.core.util import read_json

    summary = read_json(root / "recording_summary.json") or {}
    timing = read_json(root / "timing_report.json") or {}
    problems: list[str] = []
    out: dict[str, Any] = {"path": str(root), "problems": problems}
    if is_live(root):
        problems.append("recording in progress")
        out["verdicts"] = {"COMPLETE": NOT_COUNTABLE, "TIMING": NOT_COUNTABLE, "SYNCED": NA}
        return out

    joined = summary.get("joined") or {}
    if is_camrec_recording(root):
        out["format"] = "camrec"
        out["schema_errors"] = _schema_errors(root)
        problems += out["schema_errors"]
        frames = summary.get("frames") or {}
        missing = frames.get("missing")
        # Session copies retain the original absolute joined.path in their summary.
        # Always inspect the file in this recording root, never the source copy.
        joined_path = str(joined.get("path") or "")
        video_name = PureWindowsPath(joined_path).name if "\\" in joined_path else Path(joined_path).name
        video_ok = bool(joined.get("verified")) and bool(video_name) and (root / video_name).is_file()
        cfr = (summary.get("timing") or {}).get("cfr_ok")
        session = read_json(root / "session.json") or {}
        sync_mode = (session.get("clock") or {}).get("mode") == "sync-device"
    else:
        out["format"] = "v5.4"
        missing = None
        if "frames_missing_during_recording" in summary:
            missing = int(summary.get("frames_missing_during_recording") or 0) + int(
                summary.get("frames_lost_unwritable") or 0)
        video_ok = bool(joined.get("file")) and (root / joined["file"]).exists()
        cfr = timing.get("cfr_ok", joined.get("constant_rate"))
        sync_mode = False
    if not video_ok:
        problems.append("no verified joined video")
    raws = pending_raw(root)
    if raws:
        problems.append(f"{len(raws)} RAW chunk(s) not encoded yet (run camrec recover)")
    if missing is None:
        complete = NOT_COUNTABLE if video_ok and not raws else FAIL
        problems.append("frame losses cannot be counted (no summary)")
    else:
        if missing:
            problems.append(f"{missing} frame(s) missing")
        complete = PASS if (video_ok and not raws and not missing) else FAIL
    if out.get("schema_errors"):
        complete = FAIL
    if cfr is None:
        timing_v = NOT_COUNTABLE
        problems.append("no frame-timing analysis (no camera timestamps?)")
    else:
        timing_v = PASS if cfr else FAIL
        if not cfr:
            problems += list(timing.get("problems") or ["frame times are not a constant-rate grid"])
    synced_v = NA
    if sync_mode:
        audit = (summary.get("audits") or {}).get("closed_loop") or {}
        if not audit or not (root.parent / "sync_events.csv").is_file():
            synced_v = NOT_COUNTABLE
            problems.append("sync pulse comparison has not been completed")
        elif (audit.get("device_total_verified") and audit.get("pulses_sent", 0) > 0
              and audit.get("frames_observed") == audit.get("pulses_sent")
              and not audit.get("missing_pulse_indices") and not audit.get("losses")):
            synced_v = PASS
        else:
            synced_v = FAIL
            problems.append("camera frames do not match the verified sync pulse train")
    out["verdicts"] = {"COMPLETE": complete, "TIMING": timing_v, "SYNCED": synced_v}
    return out


def run(args: Namespace) -> int:
    from camrec.controller.recovery import discover

    path = Path(args.path)
    if not path.exists():
        print(f"camrec check: {path} does not exist", file=sys.stderr)
        return 2
    roots = discover(path)
    results = [check_recording(r) for r in roots]
    ok = bool(results) and all(v in (PASS, NA) for r in results for v in r["verdicts"].values())
    if args.json:
        print(json.dumps({"recordings": results}, indent=1))
    else:
        if not results:
            print(f"camrec check: no recordings under {path}")
        for r in results:
            v = r["verdicts"]
            print(f"{r['path']}: COMPLETE {v['COMPLETE']}, TIMING {v['TIMING']}, SYNCED {v['SYNCED']}")
            for p in r["problems"]:
                print(f"    - {p}")
    return 0 if ok else 1
