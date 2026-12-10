"""A TOML group runs through the same controller path as an API group."""

import json
from argparse import Namespace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from camrec.commands.record import run
from camrec.controller import Controller
from camrec.controller.camera_session import Recording, RecordingConfig
from camrec.controller.group import Group
from camrec.errors import ProfileError
from camrec.settings.profiles import CameraConfig, GroupConfig, Profile, SessionConfig, load_profile, save_profile
from camrec.testing import FakeCameraSpec, FakeRig
from camrec.testing.sync_sim import SimulatedSyncDevice


def test_headless_group_profile_dispatches_roles_and_reports_results(tmp_path, monkeypatch, capsys):
    rig = FakeRig(cameras=[FakeCameraSpec(serial=f"FAKE{i:04d}", vendor="basler",
                                          model="a2A2048-114umBAS", width=64, height=48,
                                          fps=30.0, pixel_format="Mono8", tick_hz=1e9)
                           for i in (1, 2)], workdir=tmp_path / "rig")
    for key, value in rig.env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("CAMREC_CONFIG_DIR", str(tmp_path / "cfg"))
    device = SimulatedSyncDevice(board="avr", rig=rig)
    serials = ["FAKE0001", "FAKE0002"]
    profile = Profile(SessionConfig("basler", codec="FFV1", encoder="cpu"),
                      [CameraConfig(serial, f"m{i}", duration=timedelta(seconds=1),
                                    roles={"trigger_in": "Line2", "exposure_out": "Line3"})
                       for i, serial in enumerate(serials, 1)],
                      [GroupConfig(serials, "sync-device", 30.0, sync_device=device.url,
                                   duration=timedelta(seconds=1))])
    path = tmp_path / "group.toml"
    save_profile(profile, path)
    assert load_profile(path) == profile
    calls = []

    def start(group, duration):
        calls.append((tuple(group.serials), duration,
                      [cam.config.roles for cam in group.cameras]))

    def finished(group, timeout):
        return [SimpleNamespace(path=tmp_path / serial, stop_reason="duration_reached",
                                summary={"joined": {"verified": True}})
                for serial in group.serials]

    monkeypatch.setattr(Group, "start", start)
    monkeypatch.setattr(Group, "wait_finished", finished)
    exit_code = run(Namespace(profile=str(path), output=str(tmp_path / "out"), json=True,
                              log_dir=str(tmp_path / "logs")))
    assert exit_code == 0
    results = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert len(results) == 2
    assert {row["serial"] for row in results} == set(serials)
    assert all(row["verified"] for row in results)
    assert calls == [(tuple(serials), timedelta(seconds=1),
                      [{"trigger_in": "Line2", "exposure_out": "Line3"}] * 2)]


def test_headless_rotation_preserves_frame_sequence_and_joins_every_part(tmp_path, monkeypatch, capsys):
    rig = FakeRig(cameras=[FakeCameraSpec(serial="FAKE0001", vendor="basler",
                                          model="a2A2048-114umBAS", width=64, height=48,
                                          fps=30.0, pixel_format="Mono8", tick_hz=1e9)],
                  clock="real", workdir=tmp_path / "rig")
    for key, value in rig.env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("CAMREC_CONFIG_DIR", str(tmp_path / "cfg"))
    profile = Profile(SessionConfig("basler", codec="FFV1", encoder="cpu"),
                      [CameraConfig("FAKE0001", "subject", duration=timedelta(seconds=4),
                                    rotate_every="0.0005h")])
    path = tmp_path / "rotate.toml"
    save_profile(profile, path)
    code = run(Namespace(profile=str(path), output=str(tmp_path / "out"), json=True,
                         log_dir=str(tmp_path / "logs")))
    assert code == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert len(rows) >= 2 and all(row["verified"] for row in rows)
    assert [row["stop_reason"] for row in rows[:-1]] == ["rotation"] * (len(rows) - 1)
    assert rows[-1]["stop_reason"] == "duration_reached"
    import csv
    from pathlib import Path

    frame_ids = []
    camera_times = []
    for row in rows:
        root = Path(row["path"])
        with next(root.glob("*_metadata.csv")).open(newline="") as fh:
            for frame in csv.DictReader(fh):
                frame_ids.append(int(frame["frame_id"]))
                camera_times.append(int(frame["frame_time_ns"]))
    assert frame_ids == list(range(120))
    assert all(abs(b - a - 1e9 / 30) <= 2 for a, b in zip(camera_times, camera_times[1:], strict=False))


def test_rotation_at_local_time_schedules_the_next_day():
    rec = Recording.__new__(Recording)
    rec.cfg = RecordingConfig(rotate_every="at 07:00")
    rec._part_start_mono_ns = 1
    rec._next_rotation_system_ns = None
    now = datetime.now().astimezone().replace(hour=7, minute=0, second=1, microsecond=0)
    rec._schedule_rotation(int(now.timestamp() * 1e9))
    next_day = now + timedelta(days=1)
    assert rec._next_rotation_system_ns == int(next_day.replace(second=0).timestamp() * 1e9)
    assert not rec._rotation_due(int(now.timestamp() * 1e9), 2)
    assert rec._rotation_due(rec._next_rotation_system_ns, 2)


def test_rotation_rejects_invalid_direct_configuration(tmp_path):
    rig = FakeRig(cameras=[FakeCameraSpec(serial="FAKE0001", vendor="basler")], workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        cam = ctl.open_session(vendor="basler").add_camera("FAKE0001", "subject")
        for rule in ("0h", "at 25:00", "at 10:60"):
            with pytest.raises(ProfileError, match="rotate_every"):
                cam.configure(rotate_every=rule)
    finally:
        ctl.close()


def test_rotation_setup_failure_stops_with_a_verified_current_file(tmp_path, monkeypatch):
    rig = FakeRig(cameras=[FakeCameraSpec(serial="FAKE0001", vendor="basler",
                                          model="a2A2048-114umBAS", width=64, height=48,
                                          fps=30.0, pixel_format="Mono8", tick_hz=1e9)],
                  clock="real", workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        cam = ctl.open_session(vendor="basler").add_camera("FAKE0001", "subject")
        cam.configure(duration=timedelta(seconds=3), codec="FFV1", rotate_every="0.0003h")
        cam.start()

        def fail(*_args, **_kwargs):
            raise OSError("rotation folder unavailable")

        monkeypatch.setattr("camrec.controller.camera_session.unique_dir", fail)
        result = cam.wait_finished(timeout=90)
        assert result.stop_reason == "error"
        assert result.summary["joined"]["verified"]
        assert "rotation folder unavailable" in cam.recording.error
        assert len(cam.recording.results) == 1
    finally:
        ctl.close()
