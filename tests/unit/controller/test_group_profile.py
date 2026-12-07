"""A TOML group runs through the same controller path as an API group."""

import json
from argparse import Namespace
from datetime import timedelta
from types import SimpleNamespace

from camrec.commands.record import run
from camrec.controller.group import Group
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


def test_headless_refuses_requested_rotation_until_continuous_handoff_exists(tmp_path, capsys):
    profile = Profile(SessionConfig("basler"),
                      [CameraConfig("FAKE0001", "subject", rotate_every="1h")])
    path = tmp_path / "rotate.toml"
    save_profile(profile, path)
    code = run(Namespace(profile=str(path), output=str(tmp_path / "out"), json=False,
                         log_dir=str(tmp_path / "logs")))
    assert code == 2
    assert "refusing to record" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()
