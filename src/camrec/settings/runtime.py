"""Apply validated app defaults before recorder modules import config constants.

The CLI and GUI entry points call this before importing command handlers or the UI.
Direct library users may call it before importing camrec.controller or camrec.core
modules. The schema's defaults remain the shipped defaults; user overrides live in
the settings file and take effect on the next process launch.
"""

from __future__ import annotations

from camrec.core import config
from camrec.settings import schema, store

CONSTANT_NAMES = {"pylon_buffer_min_count": "PYLON_BUFFER_MIN",
                  "pylon_buffer_max_count": "PYLON_BUFFER_MAX"}


def apply_user_settings() -> dict[str, object]:
    from camrec.install_help import apply_gentl_cti
    from camrec.tools.first_run import apply_ffmpeg_path

    apply_ffmpeg_path()
    apply_gentl_cti()
    saved = store.load()
    applied = {}
    for setting in schema.SETTINGS:
        if setting.scope != "app" or setting.name not in saved.values:
            continue
        constant = CONSTANT_NAMES.get(setting.name, setting.name.upper())
        if not hasattr(config, constant):
            raise RuntimeError(f"{setting.name}: schema has no recorder constant")
        value = saved.get(setting.name)
        setattr(config, constant, value)
        applied[setting.name] = value
    # These codec descriptors are materialized at config import time.
    config.CODECS["H265"]["crf"] = config.H265_CRF
    config.CODECS["H264"]["crf"] = config.H264_CRF
    return applied
