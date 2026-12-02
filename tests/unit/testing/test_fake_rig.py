"""FakeRig: rig.json, environment, runtime control, disk-free override, fake GPU (Phase 1 Task 3)."""
import json
import subprocess
import sys

from camrec.core import disk
from camrec.testing import FakeCameraSpec, FakeRig, FaultPlan, RigSpec, fake_gpu


def make(tmp_path, **kw):
    return FakeRig(cameras=[FakeCameraSpec(serial="FAKE0001"), FakeCameraSpec(serial="FAKE0002", fps=60.0)],
                   workdir=tmp_path / "rig", **kw)


def test_rig_json_round_trip(tmp_path):
    rig = make(tmp_path, faults={"FAKE0001": FaultPlan(drop_frame_ids=[3])}, fake_gpu=True,
               external_pulses={"rate_hz": 30.0})
    data = json.loads(rig.path.read_text(encoding="utf-8"))
    assert [c["serial"] for c in data["cameras"]] == ["FAKE0001", "FAKE0002"]
    assert data["faults"]["FAKE0001"]["drop_frame_ids"] == [3]
    assert data["fake_gpu"] is True and data["external_pulses"] == {"rate_hz": 30.0}
    again = FakeRig.load(rig.path)
    assert again.to_dict() == rig.to_dict()
    assert RigSpec.from_dict(rig.to_dict()).cameras[1].fps == 60.0


def test_env_points_at_rig_json(tmp_path):
    rig = make(tmp_path)
    assert rig.env == {"CAMREC_FAKE_RIG": str(rig.path)}
    assert FakeRig.from_env(rig.env).to_dict() == rig.to_dict()
    assert FakeRig.from_env({}) is None


def test_disk_free_override(tmp_path):
    rig = make(tmp_path, disk_free_bytes=123_000_000)
    assert disk.free_bytes(tmp_path, env=rig.env) == 123_000_000
    rig.set_disk_free(5)
    assert disk.free_bytes(tmp_path, env=rig.env) == 5
    assert disk.free_bytes(tmp_path, env={}) > 1_000_000, "no rig: the real free space"


def test_disk_free_sequence_is_consumed_one_per_check(tmp_path):
    rig = make(tmp_path, disk_free_bytes=[300, 200, 100])
    probe = disk.FreeSpaceProbe(tmp_path, env=rig.env)
    assert [probe.read() for _ in range(5)] == [300, 200, 100, 100, 100]


def test_runtime_commands_cross_process(tmp_path):
    rig = make(tmp_path)
    code = ("import sys; from camrec.testing import FakeRig; "
            "FakeRig.load(sys.argv[1]).inject('FAKE0002', 'disconnect', for_s=1.5)")
    subprocess.run([sys.executable, "-c", code, str(rig.path)], check=True)
    cmds = rig.control.read_new()
    assert cmds == [{"serial": "FAKE0002", "kind": "disconnect", "for_s": 1.5}]
    assert rig.control.read_new() == [], "each command is delivered once per reader"


def test_fake_gpu_only_when_enabled(tmp_path):
    assert fake_gpu.enabled(make(tmp_path, fake_gpu=True).env) is True
    assert fake_gpu.enabled(make(tmp_path / "b").env) is False
    assert fake_gpu.enabled({}) is False
    spec = fake_gpu.ENCODER
    assert spec.name == "fakegpu" and spec.is_gpu and spec.ffmpeg_codec == "libx264"


def test_rig_without_workdir_uses_a_temp_folder():
    rig = FakeRig(cameras=[FakeCameraSpec(serial="X")])
    try:
        assert rig.path.exists()
    finally:
        rig.cleanup()
    assert not rig.path.exists()
