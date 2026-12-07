"""The Qt tile renders the owned preview after the camera returns its frame buffers."""

import pytest
from PySide6.QtCore import QTime

from camrec.controller import Controller
from camrec.platform import is_locked
from camrec.testing import FakeCameraSpec, FakeRig


@pytest.mark.gui
def test_preview_before_record_owns_and_releases_camera(qtbot, tmp_path):
    from camrec.ui.record_view import CameraTile

    rig = FakeRig(cameras=[FakeCameraSpec(serial="FAKE0001", vendor="basler",
                                          model="a2A2048-114umBAS", width=64, height=48,
                                          fps=30.0, pixel_format="Mono8", tick_hz=1e9)],
                  workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        session = ctl.open_session(vendor="basler")
        info = ctl.enumerate()[0]
        tile = CameraTile(session, info)
        qtbot.addWidget(tile)
        tile._toggle_preview()
        assert tile._preview_handle is not None, tile.status.text()
        assert is_locked(ctl.camera_lock_path(info))
        tile.refresh()
        assert tile.preview.pixmap() is not None
        assert not tile.preview.pixmap().isNull()
        tile.stop_preview()
        assert not is_locked(ctl.camera_lock_path(info))
    finally:
        ctl.close()


@pytest.mark.gui
def test_record_tile_renders_preview(qtbot, monkeypatch, tmp_path):
    from camrec.ui.record_view import CameraTile

    monkeypatch.setattr("camrec.controller.camera_session.available_ram_bytes", lambda: 16 << 30)

    rig = FakeRig(cameras=[FakeCameraSpec(serial="FAKE0001", vendor="basler",
                                          model="a2A2048-114umBAS", width=32, height=24,
                                          fps=30.0, pixel_format="Mono8", tick_hz=1e9)],
                  workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        session = ctl.open_session(vendor="basler")
        info = ctl.enumerate()[0]
        tile = CameraTile(session, info)
        qtbot.addWidget(tile)
        tile.subject.setText("m1")
        tile.duration.setTime(QTime(0, 0, 1))
        tile._start()
        assert tile.camera.recording is not None, tile.status.text()
        tile.camera.wait_finished(timeout=120)
        tile.refresh()
        assert tile.preview.pixmap() is not None
        assert not tile.preview.pixmap().isNull()
    finally:
        ctl.close()


@pytest.mark.gui
def test_setup_essentials_apply_to_the_next_recording(qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QDoubleSpinBox

    from camrec.ui.app import create_main_window
    from camrec.ui.record_view import CameraTile

    monkeypatch.setattr("camrec.controller.camera_session.available_ram_bytes", lambda: 16 << 30)

    rig = FakeRig(cameras=[FakeCameraSpec(serial="FAKE0001", vendor="basler",
                                          model="a2A2048-114umBAS", width=32, height=24,
                                          fps=30.0, pixel_format="Mono8", tick_hz=1e9)],
                  workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        window = create_main_window(ctl)
        qtbot.addWidget(window)
        exposure = window.findChild(QDoubleSpinBox, "setup:exposure_us:FAKE0001")
        exposure.setValue(3000.0)
        tile = window.findChild(CameraTile, "cameraTile:FAKE0001")
        tile.subject.setText("m1")
        tile.duration.setTime(QTime(0, 0, 1))
        tile._start()
        assert tile.camera.config.settings["exposure_us"] == 3000.0
        assert tile.camera.recording is not None, tile.status.text()
        tile.camera.wait_finished(timeout=120)
    finally:
        ctl.close()


@pytest.mark.gui
def test_unknown_camera_can_be_added_from_model_window(qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QWidget

    from camrec.ui.model_library import ModelLibraryWindow

    monkeypatch.setenv("CAMREC_PORTABLE", str(tmp_path / "portable"))
    rig = FakeRig(cameras=[FakeCameraSpec(serial="NEW0001", vendor="basler",
                                          model="a2A5328-15umBAS", width=32, height=24,
                                          fps=15.0, pixel_format="Mono8", tick_hz=1e9)],
                  workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        parent = QWidget()
        qtbot.addWidget(parent)
        window = ModelLibraryWindow(ctl, parent)
        window._probe()
        assert window.add_button.isEnabled(), window.details.toPlainText()
        window._add()
        assert "a2A5328-15umBAS" in window.property("modelIds")
        assert "L1" in window.details.toPlainText()
    finally:
        ctl.close()


@pytest.mark.gui
def test_camera_tile_popout_returns_to_record_view(qtbot, tmp_path):
    from camrec.ui.record_view import RecordView

    rig = FakeRig(cameras=[FakeCameraSpec(serial="FAKE0001", vendor="basler",
                                          model="a2A2048-114umBAS", width=32, height=24,
                                          fps=30.0, pixel_format="Mono8", tick_hz=1e9)],
                  workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        view = RecordView(ctl)
        qtbot.addWidget(view)
        tile = view.tiles[0]
        view._pop_out(tile)
        dialog = view.popouts["FAKE0001"]
        assert tile.parent() is dialog
        dialog.close()
        assert tile.parent() is view
        assert "FAKE0001" not in view.popouts
    finally:
        ctl.close()
