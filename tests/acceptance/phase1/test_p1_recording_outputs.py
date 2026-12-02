"""Phase 1 / Single-camera recording: output contract, verification, check verdicts, golden v5.4 equivalence."""
import json

import pytest

from helpers import check_json, events_jsonl, metadata_rows, summary

pytestmark = pytest.mark.phase1

V54_COLUMNS = {"session_frame_index", "chunk", "encoder", "encoder_quality", "decoded_md5", "frame_id",
               "block_id", "camera_timestamp_ticks", "frame_time_ns", "frame_time_utc", "host_latency_us",
               "exposure_us", "gain_db", "crc_ok", "segment", "raw_md5"}
SUMMARY_KEYS = {"schema_version", "app_version", "camera", "descriptor", "duration", "stop_reason", "frames",
                "timing", "audits", "joined", "encoder", "ram_pool"}


def record(controller, rig, seconds=3, codec="FFV1", serial="FAKE0001", **cfg):
    cam = controller(rig).open_session(vendor="basler").add_camera(serial, subject_id="m1")
    cam.configure(duration=f"00:00:{seconds:02d}", codec=codec, **cfg)
    cam.start()
    return cam.wait_finished(timeout=600)


@pytest.mark.parametrize("codec", ["FFV1", "H264", "H265"])
def test_recording_folder_contract(controller, make_rig, codec):
    res = record(controller, make_rig(1), codec=codec)
    rec = res.path
    assert rec.parent.name != rec.name and (rec.parent / "session_group.json").exists()
    assert rec.name.startswith("m1_FAKE0001_")
    for name in ("session.json", "recording_summary.json", "events.csv", "events.jsonl",
                 "timing_report.json", "camera_model.resolved.toml"):
        assert (rec / name).exists(), name
    assert not (rec.parent / "session.json").exists(), "group file must not be named session.json"
    videos = list(rec.glob("*.mkv" if codec == "FFV1" else "*.mp4"))
    assert len(videos) == 1
    assert not (rec / "raw_staging").exists(), "RAW must be gone after verified join"

    s = summary(rec)
    assert SUMMARY_KEYS <= s.keys()
    assert s["app_version"] == "0.1"
    assert s["camera"] == {"vendor": "basler", "model": "a2A2048-114umBAS", "serial": "FAKE0001"}
    assert s["descriptor"]["id"] == "basler/a2A2048-114umBAS"
    assert s["joined"]["verified"] is True and s["joined"]["mixed_encoders"] is False
    assert s["frames"]["missing"] == 0
    assert s["encoder"]["ffmpeg_version"]
    assert s["timing"]["cfr_ok"] is True
    assert abs(s["timing"]["measured_fps"] - 30.0) < 0.01

    rows = metadata_rows(rec)
    assert V54_COLUMNS | {"pulse_index", "line_status"} <= rows[0].keys()
    assert len(rows) == s["frames"]["recorded"]
    assert [int(r["session_frame_index"]) for r in rows] == list(range(len(rows)))

    session = json.loads((rec / "session.json").read_text())
    assert {"encoder", "preset", "crf", "ffmpeg_version"} <= session["encoder_binding"].keys()


def test_outputs_validate_against_shipped_schemas(controller, make_rig, camrec):
    from importlib import resources

    import jsonschema
    res = record(controller, make_rig(1))
    schemas = resources.files("camrec").joinpath("resources/schemas")
    for fname, schema_name in [("recording_summary.json", "recording_summary.schema.json"),
                               ("session.json", "session.schema.json")]:
        schema = json.loads(schemas.joinpath(schema_name).read_text())
        jsonschema.validate(json.loads((res.path / fname).read_text()), schema)
    group = json.loads(schemas.joinpath("session_group.schema.json").read_text())
    jsonschema.validate(json.loads((res.path.parent / "session_group.json").read_text()), group)


def test_events_jsonl_structure(controller, make_rig):
    res = record(controller, make_rig(1))
    events = events_jsonl(res.path)
    assert events, "no events"
    for e in events:
        assert {"time_unix_nano", "severity_text", "body", "attributes"} <= e.keys()
        assert "event" in e["attributes"]
    names = {e["attributes"]["event"] for e in events}
    assert {"recording_started", "recording_stopped", "chunk_verified", "joined"} <= names


def test_check_passes_on_clean_recording(controller, make_rig):
    rig = make_rig(1)
    res = record(controller, rig)
    code, data = check_json(res.path, env=rig.env)
    assert code == 0
    v = data["recordings"][0]["verdicts"]
    assert v["COMPLETE"] == "pass" and v["TIMING"] == "pass"


def test_check_fails_on_counted_loss(controller, make_rig, testing):
    rig = make_rig(1, faults={"FAKE0001": testing.FaultPlan(drop_frame_ids=[20, 21, 22])})
    res = record(controller, rig)
    s = res.summary
    assert s["frames"]["missing"] == 3
    assert s["frames"]["lost_by_cause"]["camera"] + s["frames"]["lost_by_cause"]["transport"] == 3
    code, data = check_json(res.path, env=rig.env)
    assert code != 0
    assert data["recordings"][0]["verdicts"]["COMPLETE"] == "fail"
    ids = [int(r["frame_id"]) for r in metadata_rows(res.path)]
    assert 20 not in ids and 23 in ids, "video is never padded"


def test_timing_report(controller, make_rig, cli):
    rig = make_rig(1)
    res = record(controller, rig)
    cli("timing-report", res.path, env=rig.env, check=True)
    rep = json.loads((res.path / "timing_report.json").read_text())
    assert abs(rep["measured_fps"] - 30.0) < 0.01


def test_camera_clock_drift_corrected(controller, testing, make_rig):
    cams = [testing.FakeCameraSpec(serial="FAKE0001", vendor="basler", model="a2A2048-114umBAS",
                                   width=64, height=48, fps=30.0, pixel_format="Mono8", tick_hz=1e9,
                                   clock_ppm=80.0)]
    res = record(controller, make_rig(cameras=cams), seconds=20)
    assert abs(res.summary["timing"]["measured_fps"] - 30.0 * (1 + 80e-6)) < 1e-3


# ---------------------------------------------------------------- golden equivalence with v5.4

def test_golden_equivalence_with_v54(controller, testing, make_rig, tmp_path):
    """Same synthetic frame stream through v5.4 and camrec: identical RAW MD5s, frame ids, camera
    timestamps and FFV1 decoded MD5s (plan §12.1)."""
    rig = make_rig(1)
    legacy_dir = testing.legacy.run_v54(rig, seconds=5, output_dir=tmp_path / "v54", codec="FFV1")
    new = record(controller, rig, seconds=5, codec="FFV1")
    old_rows = metadata_rows(legacy_dir)
    new_rows = metadata_rows(new.path)
    assert len(old_rows) == len(new_rows)
    for col in ("raw_md5", "frame_id", "camera_timestamp_ticks", "decoded_md5", "exposure_us", "gain_db"):
        assert [r[col] for r in old_rows] == [r[col] for r in new_rows], col


def test_v54_recording_folders_still_readable(cli, testing, make_rig, tmp_path):
    rig = make_rig(1)
    legacy_dir = testing.legacy.run_v54(rig, seconds=3, output_dir=tmp_path / "v54", codec="FFV1")
    code, data = check_json(legacy_dir, env=rig.env)
    assert code == 0, data
    proc = cli("timing-report", legacy_dir, env=rig.env)
    assert proc.returncode == 0
