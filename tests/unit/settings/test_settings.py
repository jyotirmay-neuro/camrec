"""Settings schema, profiles and v5.4 settings import (Phase 1 Task 5)."""
import json
import subprocess
import sys
from datetime import timedelta

import pytest

from camrec import errors
from camrec.core import config
from camrec.settings import legacy, profiles, schema, store

# ---------------------------------------------------------------- schema


def test_every_setting_is_fully_described():
    assert len(schema.SETTINGS) >= 30
    names = [s.name for s in schema.SETTINGS]
    assert len(names) == len(set(names)), "unique names"
    for s in schema.SETTINGS:
        assert s.type in schema.TYPES, s.name
        assert s.scope in {"app", "session", "camera"}, s.name
        assert s.help and s.help[0].isupper(), f"{s.name} needs help text"
        schema.validate(s.name, s.default)        # every default is valid


def test_defaults_come_from_core_config():
    assert schema.get("h265_crf").default == config.H265_CRF
    assert schema.get("gop_frames").default == config.GOP_FRAMES
    assert schema.get("fsync_interval_s").default == config.FSYNC_INTERVAL_S
    assert schema.get("min_frame_psnr_db").default == config.MIN_FRAME_PSNR_DB
    assert schema.get("pylon_buffer_bytes").default == config.PYLON_BUFFER_BYTES


def test_duration_setting():
    d = schema.get("duration")
    assert (d.default, d.min, d.max, d.type, d.scope) == ("05:00:00", "00:00:01", "24:00:00", "duration", "camera")


@pytest.mark.parametrize("name,value", [("h265_crf", 52), ("h265_crf", -1), ("codec", "MJPEG"), ("chunk_minutes", 1),
                                        ("duration", "24:00:01"), ("gop_frames", "sixty"), ("fps", 0)])
def test_validate_rejects(name, value):
    with pytest.raises(errors.ProfileError) as exc:
        schema.validate(name, value)
    assert name in str(exc.value)


def test_unknown_setting():
    with pytest.raises(errors.ProfileError, match="no_such"):
        schema.validate("no_such", 1)


# ---------------------------------------------------------------- durations

@pytest.mark.parametrize("text,expected", [("00:00:01", timedelta(seconds=1)), ("24:00:00", timedelta(hours=24)),
                                           ("05:30:15", timedelta(hours=5, minutes=30, seconds=15)), ("free", None),
                                           ("FREE", None)])
def test_parse_duration_ok(text, expected):
    assert schema.parse_duration(text) == expected


@pytest.mark.parametrize("text", ["24:00:01", "25:00:00", "00:00:00", "-00:00:01", "1h", "5:00", "00:60:00",
                                  "00:00:60", "", "05:00:00 "])
def test_parse_duration_rejects(text):
    with pytest.raises(errors.ProfileError):
        schema.parse_duration(text)


def test_too_long_is_its_own_error_type():
    with pytest.raises(errors.DurationTooLong):
        schema.parse_duration("24:00:01")


# ---------------------------------------------------------------- profiles

GOOD = """
schema_version = 1
[session]
vendor = "basler"
codec = "FFV1"
encoder = "cpu"
chunk_minutes = 5

[[camera]]
serial = "FAKE0001"
subject_id = "m1"
duration = "00:00:05"
clock = "free-run"
rotate_every = "off"

[[camera]]
serial = "FAKE0002"
subject_id = "m2"
duration = "free"

[[group]]
cameras = ["FAKE0001", "FAKE0002"]
clock = "sync-device"
sync_device = "sim://x"
rate_hz = 30.0
duration = "00:00:05"
"""


def write(tmp_path, text):
    p = tmp_path / "p.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_load_good_profile(tmp_path):
    p = profiles.load_profile(write(tmp_path, GOOD))
    assert p.session.vendor == "basler" and p.session.codec == "FFV1" and p.session.encoder == "cpu"
    a, b = p.cameras
    assert a.duration == timedelta(seconds=5) and a.clock == "free-run"
    assert b.duration is None, "free run"
    (g,) = p.groups
    assert g.cameras == ["FAKE0001", "FAKE0002"] and g.rate_hz == 30.0 and g.duration == timedelta(seconds=5)


def test_defaults_fill_missing_fields(tmp_path):
    p = profiles.load_profile(write(tmp_path, 'schema_version = 1\n[session]\nvendor = "basler"\n'
                                              '[[camera]]\nserial = "S"\nsubject_id = "m"\n'))
    assert p.cameras[0].duration == timedelta(hours=5)
    assert p.session.codec == config.DEFAULT_CODEC and p.session.encoder == "auto"
    assert p.cameras[0].clock == "free-run" and p.cameras[0].rotate_every == "off"


@pytest.mark.parametrize("patch,key", [
    (('duration = "00:00:05"', 'duration = "24:00:01"'), "camera[0].duration"),
    (('subject_id = "m1"', 'subject_id = ""'), "camera[0].subject_id"),
    (('codec = "FFV1"', 'codec = "MJPEG"'), "session.codec"),
    (('clock = "free-run"', 'clock = "sometimes"'), "camera[0].clock"),
    (('rate_hz = 30.0', 'rate_hz = -1.0'), "group[0].rate_hz"),
    (('cameras = ["FAKE0001", "FAKE0002"]', 'cameras = ["FAKE0001", "NOPE"]'), "group[0].cameras"),
    (('sync_device = "sim://x"', ''), "group[0].sync_device"),
    (('chunk_minutes = 5', 'chunk_minutes = 5\nmystery = 1'), "session.mystery"),
    (('schema_version = 1', 'schema_version = 7'), "schema_version"),
    (('rotate_every = "off"', 'rotate_every = "often"'), "camera[0].rotate_every"),
])
def test_profile_errors_name_the_key(tmp_path, patch, key):
    with pytest.raises(errors.ProfileError) as exc:
        profiles.load_profile(write(tmp_path, GOOD.replace(*patch)))
    assert key in str(exc.value)


def test_duplicate_serial_rejected(tmp_path):
    with pytest.raises(errors.ProfileError, match="FAKE0001"):
        profiles.load_profile(write(tmp_path, GOOD.replace('serial = "FAKE0002"', 'serial = "FAKE0001"')))


def test_not_toml(tmp_path):
    with pytest.raises(errors.ProfileError, match="TOML"):
        profiles.load_profile(write(tmp_path, "this is = = not toml"))


def test_profile_round_trip(tmp_path):
    p = profiles.load_profile(write(tmp_path, GOOD))
    out = tmp_path / "again.toml"
    profiles.save_profile(p, out)
    assert profiles.load_profile(out) == p


# ---------------------------------------------------------------- settings store

def test_store_defaults_and_save(monkeypatch, tmp_path):
    monkeypatch.delenv("CAMREC_PORTABLE", raising=False)
    monkeypatch.setenv("CAMREC_CONFIG_DIR", str(tmp_path / "cfg"))
    s = store.load()
    assert s.get("h265_crf") == config.H265_CRF
    s.set("h265_crf", 18)
    with pytest.raises(errors.ProfileError):
        s.set("h265_crf", 99)
    store.save(s)
    data = json.loads((tmp_path / "cfg" / "settings.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == "1.0" and data["values"] == {"h265_crf": 18}, "only non-defaults are stored"
    assert store.load().get("h265_crf") == 18


# ---------------------------------------------------------------- v5.4 import

def v54_file(tmp_path, **values):
    base = {"output_dir": str(tmp_path), "exposure_us": 8000.0, "gain_db": 1.5, "fps": 30.0, "binning": 2,
            "binning_mode": "Average", "roi": None, "max_duration": "05:00:00", "chunk_minutes": 5.0,
            "codec": "H265", "encoder_choice": "auto", "ram_buffer": "1024", "record_name": "mouse",
            "view": "Real values (x1)", "show_clipped": True, "popout_open": False, "popout_geometry": "",
            "encoder_speed": {"machine": "x"}}
    base.update(values)
    p = tmp_path / "recorder_settings.json"
    p.write_text(json.dumps(base), encoding="utf-8")
    return p


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    monkeypatch.delenv("CAMREC_PORTABLE", raising=False)
    monkeypatch.setenv("CAMREC_CONFIG_DIR", str(tmp_path / "cfg"))
    return tmp_path / "cfg"


def test_import_maps_values_and_keeps_the_original(tmp_path, cfg):
    old = v54_file(tmp_path)
    before = old.read_bytes()
    r = legacy.import_v54_settings(old)
    assert old.read_bytes() == before, "the v5.4 file is never changed or moved"
    assert r.duration == timedelta(hours=5)
    data = json.loads((cfg / "settings.json").read_text(encoding="utf-8"))
    assert data["migrated_from"] == str(old)
    v = data["values"]
    assert v["exposure_us"] == 8000.0 and v["gain_db"] == 1.5 and v["binning"] == 2 and v["codec"] == "H265"
    assert v["output_dir"] == str(tmp_path)
    assert data["ui"]["record_name"] == "mouse"
    assert (cfg / "v5.4_recorder_settings.json").read_bytes() == before, "a copy is kept next to the new settings"


@pytest.mark.parametrize("old,expected,warns", [("00:00:00", None, False), ("48:00:00", None, True),
                                                ("01:30:00", timedelta(hours=1, minutes=30), False)])
def test_import_duration_mapping(tmp_path, cfg, old, expected, warns):
    r = legacy.import_v54_settings(v54_file(tmp_path, max_duration=old))
    assert r.duration == expected
    assert bool(r.warnings) == warns


def test_import_keeps_unknown_keys(tmp_path, cfg):
    r = legacy.import_v54_settings(v54_file(tmp_path, future_thing=1))
    data = json.loads((cfg / "settings.json").read_text(encoding="utf-8"))
    assert data["unmapped"]["future_thing"] == 1 and r.unmapped == ["future_thing"]


# ---------------------------------------------------------------- CLI

def run(*args, env=None):
    import os
    e = dict(os.environ, **(env or {}))
    return subprocess.run([sys.executable, "-m", "camrec", *map(str, args)], capture_output=True, text=True, env=e)


def test_cli_settings_list_json():
    data = json.loads(run("settings", "--list", "--json").stdout)
    assert {"name", "type", "unit", "default", "min", "max", "scope", "advanced", "help"} <= data[0].keys()
    assert any(s["name"] == "duration" and s["max"] == "24:00:00" for s in data)


def test_cli_settings_list_text():
    out = run("settings", "--list").stdout
    assert "h265_crf" in out and "duration" in out


def test_cli_record_rejects_bad_profile_with_exit_2(tmp_path):
    p = write(tmp_path, GOOD.replace('duration = "00:00:05"', 'duration = "24:00:01"', 1))
    proc = run("record", "--profile", p, "--output", tmp_path / "out")
    assert proc.returncode == 2
    assert "camera[0].duration" in proc.stderr
    assert not (tmp_path / "out").exists(), "nothing is created before validation passes"
