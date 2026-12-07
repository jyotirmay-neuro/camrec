"""App overrides are loaded before modules copy their config constants."""

import json
import os
import subprocess
import sys


def test_user_app_defaults_reach_encoder_and_driver_imports(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps({"values": {
        "h265_crf": 18,
        "default_preset": "fast",
        "pylon_buffer_min_count": 60,
    }}), encoding="utf-8")
    env = {**os.environ, "CAMREC_CONFIG_DIR": str(tmp_path)}
    code = ("from camrec.settings.runtime import apply_user_settings; apply_user_settings(); "
            "from camrec.core import config; from camrec.core import encoders; "
            "from camrec.drivers import basler; "
            "assert config.CODECS['H265']['crf'] == 18; "
            "assert encoders.DEFAULT_PRESET == 'fast'; "
            "assert basler.PYLON_BUFFER_MIN == 60")
    proc = subprocess.run([sys.executable, "-c", code], env=env, text=True, capture_output=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
