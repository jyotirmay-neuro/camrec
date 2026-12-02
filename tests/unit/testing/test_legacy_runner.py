"""run_v54: the v5.4 recorder driven headless against fakepylon; golden outputs (Phase 1 Task 2)."""
import dataclasses
import json
from pathlib import Path

import pytest

from camrec.testing import FaultPlan, RigSpec
from camrec.testing.legacy import golden, run_v54

GOLDEN = Path(__file__).resolve().parents[1] / "golden" / "v54_ffv1_32x24_30f.json"


def rig(**faults):
    cams = [dataclasses.replace(c) for c in golden.GOLDEN_RIG.cameras]
    return RigSpec(cameras=cams, faults={"FAKE0001": FaultPlan(**faults)} if faults else {})


@pytest.fixture(scope="module")
def v54_run(tmp_path_factory):
    return run_v54(golden.GOLDEN_RIG, seconds=golden.GOLDEN_SECONDS, output_dir=tmp_path_factory.mktemp("v54"),
                   codec=golden.GOLDEN_CODEC)


def test_run_produces_a_joined_verified_recording(v54_run):
    rec = v54_run
    assert (rec / f"{rec.name}.mkv").exists(), list(rec.iterdir())
    assert not (rec / "raw_staging").exists()
    summary = json.loads((rec / "recording_summary.json").read_text(encoding="utf-8"))
    assert summary["joined"]
    r = golden.metadata_rows(rec)
    assert len(r) == 30
    assert [int(x["frame_id"]) for x in r] == list(range(30))
    assert all(x["decoded_md5"] == x["md5"] for x in r), "FFV1 is bit-exact"


def test_matches_frozen_golden(v54_run):
    """Re-freeze (only on purpose): python -m camrec.testing.legacy.golden tests/unit/golden/v54_ffv1_32x24_30f.json"""
    assert GOLDEN.exists(), "golden file missing"
    assert golden.golden_view(v54_run) == json.loads(GOLDEN.read_text(encoding="utf-8"))["rows"]


def test_dropped_frames_are_counted_not_padded(tmp_path):
    rec = run_v54(rig(drop_frame_ids=[10, 11]), seconds=1.0, output_dir=tmp_path, codec="FFV1")
    ids = [int(x["frame_id"]) for x in golden.metadata_rows(rec)]
    assert 10 not in ids and 11 not in ids and len(ids) == 30
    events = (rec / "events.csv").read_text(encoding="utf-8")
    assert "frame_gap" in events


def test_crash_leaves_raw_for_recovery(tmp_path):
    rec = run_v54(rig(crash_after_frames=20), seconds=2.0, output_dir=tmp_path, codec="FFV1")
    assert list(rec.glob("raw_staging/chunk_*.raw")), "a crash must leave RAW behind"
    assert not list(rec.glob("*.mkv"))


def test_v54_refuses_placeholder_nodes(tmp_path):
    """Characterises a latent v5.4 bug: with pypylon >= 26.6 placeholder nodes (confirmed on pypylon 26.10 and
    Basler's camera emulator), v5.4 reads a missing BalanceWhiteAuto as '?' and refuses to start. The camrec
    Basler driver must test node presence with IsValid()/IsReadable(), never `is not None` (plan §3.1)."""
    import subprocess
    import sys
    rig_file = tmp_path / "rig.json"
    rig_file.write_text(json.dumps(golden.GOLDEN_RIG.to_dict()), encoding="utf-8")
    proc = subprocess.run([sys.executable, "-m", "camrec.testing.legacy.child", "--rig", str(rig_file),
                           "--serial", "FAKE0001", "--out", str(tmp_path / "out"), "--frames", "5",
                           "--placeholders"], capture_output=True, text=True, timeout=120)
    assert proc.returncode != 0
    assert "BalanceWhiteAuto = ?" in proc.stderr
