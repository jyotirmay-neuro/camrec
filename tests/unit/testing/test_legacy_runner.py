"""run_v54: the v5.4 recorder driven headless against fakepylon; golden outputs (Phase 1 Task 2)."""
import dataclasses
import json
from pathlib import Path

import pytest

from camrec.testing import FaultPlan, RigSpec
from camrec.testing.legacy import golden, run_v54
from camrec.testing.legacy.runner import adapt_reference_ffmpeg9

GOLDEN = Path(__file__).resolve().parents[1] / "golden" / "v54_ffv1_32x24_30f.json"


def test_reference_adapter_accepts_linux_n9_version():
    class Encoder:
        version_line = "ffmpeg version n9.0.2"

        def _run_to_end(self, cmd, *_args, **_kwargs):
            return cmd

    encoder = Encoder()
    result = adapt_reference_ffmpeg9(encoder)
    assert result is None
    command = encoder._run_to_end(["-bsf:v", "setts=time_base=1/1000000:pts=round(PTS*33333.333333333):"
                                  "duration=round(33333.333333333)"])
    assert command[1].startswith("setts=pts=")
    assert "*33.333333333" in command[1]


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


@pytest.fixture(scope="module")
def core_run(tmp_path_factory):
    return run_v54(golden.GOLDEN_RIG, seconds=golden.GOLDEN_SECONDS, output_dir=tmp_path_factory.mktemp("core"),
                   codec=golden.GOLDEN_CODEC, core=True)


def test_extracted_core_matches_frozen_golden(core_run):
    """Phase 1 Task 4: v5.4's camera worker running on camrec.core must reproduce v5.4's output exactly."""
    assert golden.golden_view(core_run) == json.loads(GOLDEN.read_text(encoding="utf-8"))["rows"]
    assert (core_run / f"{core_run.name}.mkv").exists()


def test_matches_frozen_golden(v54_run):
    """Re-freeze (only on purpose): python -m camrec.testing.legacy.golden tests/unit/golden/v54_ffv1_32x24_30f.json"""
    assert GOLDEN.exists(), "golden file missing"
    assert golden.golden_view(v54_run) == json.loads(GOLDEN.read_text(encoding="utf-8"))["rows"]


def test_core_routing_really_replaces_the_pipeline():
    import subprocess
    import sys
    code = ("from camrec.testing.legacy import v54; from camrec.testing.legacy.runner import route_v54_through_core; "
            "import camrec.core.encode_service as es, camrec.core.raw_writer as rw, camrec.core.pool as pool; "
            "n = route_v54_through_core(v54); "
            "print(n, v54.ChunkEncoder is es.ChunkEncoder, v54.RawChunkWriter is rw.RawChunkWriter, "
            "v54.FramePool is pool.FramePool, v54.CameraWorker.__module__)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    assert int(out[0]) >= 150, f"only {out[0]} names routed"
    assert out[1:4] == ["True", "True", "True"]
    assert out[4] == "camrec.testing.legacy.v54", "the camera worker itself stays v5.4's"


@pytest.mark.parametrize("core", [False, True], ids=["v54", "core"])
def test_dropped_frames_are_counted_not_padded(tmp_path, core):
    rec = run_v54(rig(drop_frame_ids=[10, 11]), seconds=1.0, output_dir=tmp_path, codec="FFV1", core=core)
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
