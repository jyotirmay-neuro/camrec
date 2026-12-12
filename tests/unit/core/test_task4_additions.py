"""Phase 1 Task 4 additions on top of the verbatim v5.4 extraction: schema versions + legacy adapter,
events.jsonl, triggered-mode CSV columns, ffmpeg fixes, case-correct job keys."""
import csv
import json
import os
import sys

import pytest

from camrec.core import config, ffmpeg, schemas
from camrec.core.encode_service import job_key
from camrec.core.frames import FramePacket
from camrec.testing.legacy import golden, run_v54

# ---------------------------------------------------------------- schema versions

def test_stamp_puts_schema_version_first_and_keeps_data():
    data = {"a": 1}
    out = schemas.stamp(data)
    assert list(out)[0] == "schema_version" and out["schema_version"] == schemas.SCHEMA_VERSION
    assert out["a"] == 1 and "schema_version" not in data, "stamp() returns a new dict"
    assert schemas.stamp({"schema_version": "9.9", "a": 1})["schema_version"] == "9.9"


def test_legacy_files_read_as_0x(tmp_path):
    old = tmp_path / "recording_summary.json"
    old.write_text(json.dumps({"frames": 3}), encoding="utf-8")
    v = schemas.read_versioned(old)
    assert v.version == "0.x" and v.data == {"frames": 3} and v.is_legacy
    new = tmp_path / "new.json"
    new.write_text(json.dumps(schemas.stamp({"frames": 3})), encoding="utf-8")
    assert schemas.read_versioned(new).version == schemas.SCHEMA_VERSION


def test_newer_major_is_refused(tmp_path):
    p = tmp_path / "x.json"
    p.write_text(json.dumps({"schema_version": "99.0"}), encoding="utf-8")
    with pytest.raises(schemas.UnsupportedSchema):
        schemas.read_versioned(p)


def test_shipped_json_schemas_are_valid():
    import jsonschema
    for name in ("recording_summary", "session", "session_group"):
        schema = schemas.load_schema(name)
        jsonschema.Draft202012Validator.check_schema(schema)
        assert schema["properties"]["schema_version"]


# ---------------------------------------------------------------- triggered-mode columns (data model)

def test_csv_header_has_pulse_index_and_line_status():
    assert config.CSV_HEADER[-2:] == ["pulse_index", "line_status"]
    assert config.CSV_HEADER[:23][-1] == "md5", "v5.4 columns keep their order"


def test_frame_packet_defaults_for_new_fields():
    fields = FramePacket.__dataclass_fields__
    assert fields["pulse_index"].default is None and fields["line_status"].default is None


# ---------------------------------------------------------------- ffmpeg fixes

@pytest.mark.parametrize("vt,expected", [((4, 4), ["-vsync", "passthrough"]), ((5, 0), ["-vsync", "passthrough"]),
                                         ((5, 1), ["-fps_mode", "passthrough"]), ((7, 1), ["-fps_mode", "passthrough"]),
                                         (None, ["-fps_mode", "passthrough"])])
def test_fps_mode_args_by_version(vt, expected):
    assert ffmpeg.fps_mode_args(vt) == expected


def test_detect_returns_version_tuple():
    info = ffmpeg.detect()
    assert info.ffmpeg and info.version_tuple and info.version_tuple[0] == 9, "Phase 2 qualifies ffmpeg 9 joins"


@pytest.mark.skipif(sys.platform == "win32", reason="executable bits are a POSIX concept")
def test_find_exe_skips_non_executable_files(tmp_path, monkeypatch):
    fake = tmp_path / "ffprobe"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o644)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(ffmpeg.shutil, "which", lambda name: None)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "ffprobe").write_text("#!/bin/sh\n")
    (tmp_path / "bin" / "ffprobe").chmod(0o644)
    assert ffmpeg._find_exe("ffprobe") is None


# ---------------------------------------------------------------- job keys

def test_job_key_follows_filesystem_case_rules(tmp_path):
    a, b = job_key(tmp_path / "Cam1" / "a.raw"), job_key(tmp_path / "cam1" / "a.raw")
    if os.path.normcase("A") == "a":       # Windows: case-insensitive paths
        assert a == b
    else:
        assert a != b, "Cam1 and cam1 are different folders here"


# ---------------------------------------------------------------- end to end through the extracted core

@pytest.fixture(scope="module")
def core_rec(tmp_path_factory):
    return run_v54(golden.GOLDEN_RIG, seconds=golden.GOLDEN_SECONDS, output_dir=tmp_path_factory.mktemp("c"),
                   codec="FFV1", core=True)


def test_core_writes_versioned_summary(core_rec):
    s = json.loads((core_rec / "recording_summary.json").read_text(encoding="utf-8"))
    assert s["schema_version"] == schemas.SCHEMA_VERSION
    info = json.loads(next(core_rec.glob("chunk_*_info.json")).read_text(encoding="utf-8"))
    assert info["schema_version"] == schemas.SCHEMA_VERSION


def test_core_writes_events_jsonl_next_to_events_csv(core_rec):
    lines = (core_rec / "events.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(x) for x in lines if x.strip()]
    assert events
    for e in events:
        assert {"time_unix_nano", "severity_text", "body", "attributes"} <= e.keys()
        assert "event" in e["attributes"] and "count" in e["attributes"]
    with (core_rec / "events.csv").open(newline="", encoding="utf-8") as fh:
        assert len(list(csv.DictReader(fh))) == len(events), "one JSON line per CSV event row"


def test_core_metadata_has_new_columns(core_rec):
    with (core_rec / f"{core_rec.name}_metadata.csv").open(newline="", encoding="utf-8") as fh:
        row = next(csv.DictReader(fh))
    assert "pulse_index" in row and "line_status" in row
