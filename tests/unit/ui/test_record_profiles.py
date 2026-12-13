"""The Qt profile controls use the same TOML format as headless recording."""

import numpy as np
import pytest
from PySide6.QtCore import QTime

from camrec.controller import Controller
from camrec.controller.group import Group
from camrec.testing import FakeCameraSpec, FakeRig
from camrec.testing.sync_sim import SimulatedSyncDevice


@pytest.mark.gui
def test_three_camera_previews_fit_in_tiled_main_view(qtbot, tmp_path):
    from camrec.ui.app import create_main_window

    rig = FakeRig(cameras=[FakeCameraSpec(serial=f"B{i}", vendor="basler",
                                          model="a2A2048-114umBAS", width=64, height=48)
                           for i in range(3)], workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        window = create_main_window(ctl)
        qtbot.addWidget(window)
        window.show()
        qtbot.waitUntil(lambda: all(tile.isVisible() for tile in window.record_view.tiles))
        tiles = window.record_view.tiles
        assert window.height() == 740
        assert len({tile.y() for tile in tiles}) == 1
        assert tiles[-1].geometry().right() < window.record_view.tiles_scroll.viewport().width()
    finally:
        ctl.close()


@pytest.mark.gui
def test_switching_vendor_refreshes_per_camera_panels(qtbot, tmp_path):
    from camrec.ui.app import create_main_window

    rig = FakeRig(cameras=[FakeCameraSpec(serial="B1", vendor="basler", model="a2A2048-114umBAS"),
                           FakeCameraSpec(serial="F1", vendor="flir", model="BFS-U3-16S2M")],
                  workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        window = create_main_window(ctl)
        qtbot.addWidget(window)
        assert set(window.setup_view.fields) == {"B1"}
        window.record_view.vendor_selector.setCurrentIndex(
            window.record_view.vendor_selector.findData("flir"))
        assert set(window.setup_view.fields) == {"F1"}
        assert window.display_view.camera.currentData() == "F1"
        assert window.advanced_view.camera.currentData() == "F1"
    finally:
        ctl.close()


@pytest.mark.gui
def test_flir_camera_is_visible_and_selectable(qtbot, tmp_path):
    from camrec.ui.record_view import RecordView

    rig = FakeRig(cameras=[FakeCameraSpec(serial="F1", vendor="flir", model="BFS-U3-16S2M",
                                          width=64, height=48, fps=30, pixel_format="Mono8", tick_hz=1e9)],
                  workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        view = RecordView(ctl)
        qtbot.addWidget(view)
        assert view.session.vendor == "flir"
        assert [tile.info.serial for tile in view.tiles] == ["F1"]
        view.vendor_selector.setCurrentIndex(view.vendor_selector.findData("basler"))
        assert view.tiles == []
        view.vendor_selector.setCurrentIndex(view.vendor_selector.findData("flir"))
        assert [tile.info.serial for tile in view.tiles] == ["F1"]
    finally:
        ctl.close()


@pytest.fixture
def view(qtbot, tmp_path):
    from camrec.ui.app import create_main_window

    rig = FakeRig(cameras=[FakeCameraSpec(serial=f"FAKE{i:04d}", vendor="basler",
                                          model="a2A2048-114umBAS", width=64, height=48,
                                          fps=30.0, pixel_format="Mono8", tick_hz=1e9)
                           for i in (1, 2)], workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    win = create_main_window(ctl)
    qtbot.addWidget(win)
    try:
        yield win
    finally:
        ctl.close()


@pytest.mark.gui
def test_popout_keeps_camera_controls_and_docks_on_command(view):
    record = view.record_view
    tile = record.tiles[0]
    tile.popout.click()
    assert tile.info.serial in record.popouts
    assert tile.preview_button.isVisible() and tile.record.isVisible() and tile.stop.isVisible()
    assert tile.popout.text() == "Dock camera"
    tile.popout.click()
    assert tile.info.serial not in record.popouts
    assert tile.popout.text() == "Pop out"


@pytest.mark.gui
def test_per_camera_record_settings_and_display_only_preview(view):
    setup = view.setup_view
    a, b = view.record_view.tiles
    setup.fields[a.info.serial]["exposure_us"].setValue(2400)
    setup.fields[b.info.serial]["exposure_us"].setValue(5100)
    assert a.pending_settings["exposure_us"] == 2400
    assert b.pending_settings["exposure_us"] == 5100

    display = view.display_view
    display.camera.setCurrentIndex(display.camera.findData(a.info.serial))
    display.controls["brightness"].setValue(50)
    assert a.display_adjusted and not b.display_adjusted
    assert a.display_notice.text().startswith("DISPLAY ONLY")
    assert "display_brightness" not in a.pending_settings
    a._show_preview(np.zeros((8, 8), dtype=np.uint8))
    assert a.preview.pixmap().toImage().pixelColor(0, 0).red() > 0
    b._show_preview(np.zeros((8, 8), dtype=np.uint8))
    assert b.preview.pixmap().toImage().pixelColor(0, 0).red() == 0

    a.group_member.setChecked(True)
    view.record_view.group_rate.setValue(42)
    assert not setup.fields[a.info.serial]["fps"].isEnabled()
    assert setup.fields[a.info.serial]["fps"].value() == 42
    assert setup.fields[b.info.serial]["fps"].isEnabled()


@pytest.mark.gui
def test_starter_video_presets_apply_to_all_idle_cameras(view):
    record = view.record_view
    choice = record.profile_selector.findData("starter:FFV1")
    assert choice >= 0
    record.profile_selector.setCurrentIndex(choice)
    assert record.session.codec == "FFV1"
    assert all(tile.pending_codec == "FFV1" for tile in record.tiles)
    assert view.setup_view.fields[record.tiles[0].info.serial]["codec"].currentText() == "FFV1"


@pytest.mark.gui
def test_profile_roundtrip_updates_setup_without_applying_missing_defaults(view, monkeypatch, tmp_path):
    from camrec.settings.profiles import load_profile

    monkeypatch.setattr("camrec.ui.record_view.config_dir", lambda: tmp_path / "config")
    record = view.record_view
    path = tmp_path / "experiment.toml"
    tile = record.tiles[0]
    tile.subject.setText("mouse1")
    tile.mode.setCurrentIndex(1)
    tile.duration.setTime(QTime(0, 0, 5))
    tile.pending_settings["exposure_us"] = 3000.0
    tile.pending_roles.update({"trigger_in": "Line2", "exposure_out": "Line3"})
    tile.group_member.setChecked(True)
    record.group_device.setText("sim://test")
    record.group_duration.setTime(QTime(0, 0, 5))
    monkeypatch.setattr("camrec.ui.record_view.QFileDialog.getSaveFileName", lambda *_: (str(path), ""))
    record._save_profile()
    assert load_profile(path).cameras[0].subject_id == "mouse1"
    assert load_profile(path).groups[0].cameras == [tile.info.serial]
    tile.subject.clear()
    tile.pending_settings.clear()
    tile.pending_roles.clear()
    assert record.load_profile(path)
    assert tile.subject.text() == "mouse1"
    assert tile.pending_settings == {"exposure_us": 3000.0}
    assert tile.pending_roles == {"trigger_in": "Line2", "exposure_out": "Line3"}
    assert tile.group_member.isChecked()
    assert view.setup_view.fields[tile.info.serial]["exposure_us"].value() == 3000.0
    assert "experiment.toml" in record.profile_name.text()


@pytest.mark.gui
def test_record_all_requires_every_subject_then_starts_two_cameras(view, monkeypatch):
    from camrec.ui.record_view import RecordView

    monkeypatch.setattr("camrec.controller.camera_session.available_ram_bytes", lambda: 16 << 30)
    record: RecordView = view.record_view
    record.tiles[0].subject.setText("m1")
    record._record_all()
    assert all(tile.camera is None for tile in record.tiles)
    assert "Subject ID required" in record.profile_name.text()
    for tile in record.tiles:
        tile.subject.setText("m1")
        tile.duration.setTime(QTime(0, 0, 1))
    record._record_all()
    assert all(tile.camera and tile.camera.recording for tile in record.tiles)
    record._stop_all()
    assert all(tile.camera.wait_finished(timeout=120) for tile in record.tiles)


@pytest.mark.gui
def test_gui_group_start_uses_configured_roles_and_shared_duration(view, monkeypatch):
    rig = FakeRig.from_env(view.controller.env)
    device = SimulatedSyncDevice(board="avr", rig=rig)
    record = view.record_view
    tile = record.tiles[0]
    tile.subject.setText("m1")
    tile.pending_roles.update({"trigger_in": "Line2", "exposure_out": "Line3"})
    tile.group_member.setChecked(True)
    record.group_device.setText(device.url)
    record.group_duration.setTime(QTime(0, 0, 1))
    calls = []
    monkeypatch.setattr(Group, "start", lambda group, duration: calls.append((group.serials, duration)))
    monkeypatch.setattr(Group, "wait_finished", lambda _group, timeout: [])
    assert record._start_group(), record.group_status.text()
    assert tile.camera.config.clock == "sync-device"
    assert tile.camera.config.roles == {"trigger_in": "Line2", "exposure_out": "Line3"}
    assert calls == [((tile.info.serial,), "00:00:01")]
    assert record._group_done.wait(3)
