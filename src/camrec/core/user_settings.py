"""v5.4's settings file next to the program. Replaced by camrec.paths + the settings schema in Phase 1 Task 5.

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import os
from pathlib import Path

from camrec.core.log import log
from camrec.core.util import atomic_write_json, read_json

# ---------------------------------------------------------------------------
# Pre-recording checks
# ---------------------------------------------------------------------------

SETTINGS_FILENAME = "recorder_settings.json"


def settings_path() -> Path:
    """Next to the program (portable folder) if writable, else %APPDATA%."""
    here = Path(__file__).resolve().parent
    probe = here / ".write_test"
    try:
        probe.write_text("x")
        probe.unlink()
        return here / SETTINGS_FILENAME
    except OSError:
        d = Path(os.environ.get("APPDATA", str(Path.home()))) / "BaslerIRRecorder"
        d.mkdir(parents=True, exist_ok=True)
        return d / SETTINGS_FILENAME


def load_user_settings() -> dict:
    return read_json(settings_path()) or {}


def save_user_settings(data: dict):
    try:
        atomic_write_json(settings_path(), data)
    except Exception as exc:
        log.warning(f"Could not save settings: {exc}")
