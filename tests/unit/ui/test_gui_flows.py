"""GUI flows that used to dead-end: repeat groups, rescans, sync wiring, crash recovery and RAW discard."""

import os
import subprocess
import sys
import textwrap

import pytest
from PySide6.QtCore import QTime

from camrec.controller import Controller
from camrec.testing import FakeCameraSpec, FakeRig
from camrec.testing.sync_sim import SimulatedSyncDevice


def _rig(tmp_path, n=2, clock="virtual"):
    return FakeRig(cameras=[FakeCameraSpec(serial=f"B{i}", vendor="basler", model="a2A2048-114umBAS",
                                           width=64, height=48, fps=30.0, pixel_format="Mono8", tick_hz=1e9)
                            for i in range(n)], workdir=tmp_path / "rig", clock=clock)


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    from camrec.ui.app import create_main_window

    monkeypatch.setenv("CAMREC_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr("camrec.controller.camera_session.available_ram_bytes", lambda: 16 << 30)
    rig = _rig(tmp_path)
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    win = create_main_window(ctl)
    qtbot.addWidget(win)
    try:
        yield win
    finally:
        ctl.close()


@pytest.mark.gui
def test_group_can_be_recorded_again_in_a_new_session(window, qtbot):
    record = window.record_view
    device = SimulatedSyncDevice(board="avr", rig=FakeRig.from_env(window.controller.env))
    for tile in record.tiles:
        tile.subject.setText(f"m{tile.info.serial}")
        tile.pending_roles.update({"trigger_in": "Line2", "exposure_out": "Line3"})
        tile.group_member.setChecked(True)
    record.group_device.setText(device.url)
    record.group_duration.setTime(QTime(0, 0, 1))
    assert record._start_group(), record.group_status.text()
    first = record.session
    qtbot.waitUntil(lambda: record._group_done.is_set(), timeout=120_000)
    qtbot.waitUntil(lambda: record.group_start.isEnabled(), timeout=5_000)
    assert record._start_group(), record.group_status.text()
    assert record.session is not first
    assert [t.subject.text() for t in record.tiles] == ["mB0", "mB1"]
    qtbot.waitUntil(lambda: record._group_done.is_set(), timeout=120_000)
    assert record._group_error is None


@pytest.mark.gui
def test_group_start_explains_missing_setup_without_adding_cameras(window):
    record = window.record_view
    tile = record.tiles[0]
    tile.subject.setText("m1")
    tile.group_member.setChecked(True)
    assert not record._start_group()
    assert "Set up" in record.group_status.text()
    record.group_device.setText("serial://COM9?trigger_pin=2&feedback_B0=3")
    assert not record._start_group()
    assert "Trigger In" in record.group_status.text()
    assert tile.camera is None and not record.session.cameras


@pytest.mark.gui
def test_find_cameras_keeps_typed_subjects_and_rebuilds_setup(window):
    record = window.record_view
    record.tiles[0].subject.setText("mouse7")
    old_setup = window.setup_view
    assert record.rescan()
    assert record.tiles[0].subject.text() == "mouse7"
    assert window.setup_view is not old_setup
    record.group_rate.setValue(44)              # must not touch the deleted Setup widgets
    assert set(window.setup_view.fields) == {"B0", "B1"}


@pytest.mark.gui
def test_sync_dialog_builds_a_valid_serial_url(qtbot):
    from camrec.sync.device import find
    from camrec.ui.sync_dialog import SyncDeviceDialog, parse_url

    dialog = SyncDeviceDialog(["B0", "B1"])
    qtbot.addWidget(dialog)
    dialog.port.setEditText("COM5")
    assert dialog.validate() is None
    url = dialog.url()
    device = find(url)
    assert device.port == "COM5" and device.feedback_pins == {"B0": 3, "B1": 4} and device.trigger_pin == 2
    again = SyncDeviceDialog(["B0", "B1"], url)
    qtbot.addWidget(again)
    assert again.port_name() == "COM5" and parse_url(url)["feedback"] == {"B0": 3, "B1": 4}
    dialog.feedback["B1"].setValue(3)
    assert "own feedback pin" in dialog.validate()


@pytest.mark.gui
def test_unqualified_camera_lines_are_explained_in_setup(qtbot, tmp_path, monkeypatch):
    from camrec.ui.app import create_main_window
    from camrec.ui.setup_tests import group_problems

    monkeypatch.setenv("CAMREC_CONFIG_DIR", str(tmp_path / "cfg"))
    rig = FakeRig(cameras=[FakeCameraSpec(serial="B0", vendor="basler", model="a2A2048-114umBAS",
                                          width=640, height=480)], workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        win = create_main_window(ctl)
        qtbot.addWidget(win)
        tile = win.record_view.tiles[0]
        fields = win.setup_view.fields["B0"]
        fields["trigger_in"].setCurrentIndex(fields["trigger_in"].findData("Line2"))
        assert "not yet qualified" in fields["role_status"].text()
        tile.subject.setText("m")
        tile.group_member.setChecked(True)
        win.record_view.group_device.setText("serial://COM9?trigger_pin=2&feedback_B0=3")
        problems, _notes = group_problems(ctl, win.record_view)
        assert any("not yet qualified" in p for p in problems)
    finally:
        ctl.close()


CRASH = textwrap.dedent("""
    import os, sys, time
    from pathlib import Path
    from camrec.controller import Controller
    ctl = Controller(output_dir=Path(sys.argv[1]))
    cam = ctl.open_session(vendor="basler").add_camera("B0", subject_id="crash")
    cam.configure(duration="00:01:00", codec="FFV1")
    cam.start()
    time.sleep(3)
    os._exit(1)
""")


@pytest.mark.gui
def test_crash_leaves_raw_until_recovered_or_discarded(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from camrec.controller.recovery import pending_raw, unfinished
    from camrec.ui.app import create_main_window

    monkeypatch.setenv("CAMREC_CONFIG_DIR", str(tmp_path / "cfg"))
    rig = _rig(tmp_path, n=1, clock="real")
    out = tmp_path / "out"
    script = tmp_path / "crash.py"
    script.write_text(CRASH)
    for _ in range(2):                       # one recording to recover, one to discard
        subprocess.run([sys.executable, str(script), str(out)], env={**os.environ, **rig.env}, timeout=120)
    roots = unfinished(out)
    assert len(roots) == 2 and all(pending_raw(r) for r in roots)
    ctl = Controller(output_dir=out, env=rig.env)
    try:
        win = create_main_window(ctl)
        qtbot.addWidget(win)
        view = win.recordings_view
        assert len(view.roots) == 2 and not win.unfinished_banner.isHidden()
        view.table.selectRow(0)
        monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Cancel))
        view.discard_selected()
        assert pending_raw(view.roots[0])
        monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
        discarded = view.roots[0]
        view.table.selectRow(0)
        view.discard_selected()
        assert not pending_raw(discarded) and discarded not in view.roots
        assert len(view.roots) == 1
        view.recover(view.roots)
        qtbot.waitUntil(lambda: not view.busy(), timeout=180_000)
        assert view.roots == [] and win.unfinished_banner.isHidden()
    finally:
        ctl.close()


@pytest.mark.gui
def test_new_session_keeps_setup_values_visible(window):
    record = window.record_view
    tile = record.tiles[0]
    window.setup_view.fields["B0"]["exposure_us"].setValue(2500)
    tile.subject.setText("m1")
    tile.duration.setTime(QTime(0, 0, 1))
    tile._start()
    tile.camera.wait_finished(timeout=120)
    record.refresh()
    assert record.new_session()
    assert record.tiles[0].pending_settings["exposure_us"] == 2500
    assert window.setup_view.fields["B0"]["exposure_us"].value() == 2500
    assert record.tiles[0].camera is None and not record.tiles[0].subject.isReadOnly()
