"""Idle raw-node writes require confirmation, read-back and a durable audit."""

import json

import pytest
from PySide6.QtWidgets import QMessageBox

from camrec.controller import Controller
from camrec.testing import FakeCameraSpec, FakeRig


@pytest.mark.gui
@pytest.mark.parametrize("route", ["fake", "pylon"])
def test_advanced_write_reads_back_and_logs(qtbot, monkeypatch, tmp_path, route):
    from camrec.ui.advanced import AdvancedView

    rig = FakeRig(cameras=[FakeCameraSpec(serial="FAKE0001", vendor="basler",
                                          model="a2A2048-114umBAS", width=64, height=48,
                                          fps=30.0, pixel_format="Mono8", tick_hz=1e9)],
                  workdir=tmp_path / "rig")
    env = {**rig.env, "CAMREC_FAKE_ROUTE": route}
    ctl = Controller(output_dir=tmp_path / "out", env=env)
    try:
        view = AdvancedView(ctl)
        qtbot.addWidget(view)
        view.node_name.setText("ExposureTime")
        view._read_node()
        assert "Writable: True" in view.details.toPlainText()
        view.node_value.setText("4000")
        monkeypatch.setattr("camrec.ui.advanced.QMessageBox.question",
                            lambda *_args: QMessageBox.StandardButton.No)
        view._write_node()
        assert not (tmp_path / "out" / "advanced_changes.jsonl").exists()
        monkeypatch.setattr("camrec.ui.advanced.QMessageBox.question",
                            lambda *_args: QMessageBox.StandardButton.Yes)
        view._write_node()
        assert "4000" in view.details.toPlainText()
        entry = json.loads((tmp_path / "out" / "advanced_changes.jsonl").read_text().strip())
        assert (entry["serial"], entry["node"], entry["new"]) == ("FAKE0001", "ExposureTime", 4000)
    finally:
        ctl.close()


@pytest.mark.gui
def test_generated_advanced_controls_apply_and_audit(qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QComboBox

    from camrec.ui.app import create_main_window

    rig = FakeRig(cameras=[FakeCameraSpec(serial="FAKE0001", vendor="basler",
                                          model="a2A2048-114umBAS", width=64, height=48,
                                          fps=30.0, pixel_format="Mono8", tick_hz=1e9)],
                  workdir=tmp_path / "rig")
    monkeypatch.setattr("camrec.paths.settings_file", lambda: tmp_path / "config" / "settings.json")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        window = create_main_window(ctl)
        qtbot.addWidget(window)
        panel = window.tabs.widget(2).settings_panel
        assert len(panel.widgets) >= 30
        encoder = panel.findChild(QComboBox, "advancedSetting:encoder")
        encoder.setCurrentText("cpu")
        assert window.record_view.session.encoder == "cpu"
        mode = panel.findChild(QComboBox, "advancedSetting:binning_mode")
        mode.setCurrentText("Sum")
        assert window.record_view.tiles[0].pending_settings["binning_mode"] == "Sum"
        assert panel.widgets["h265_crf"].isEnabled()
        crf = panel.widgets["h265_crf"]
        crf.setValue(19)
        crf.editingFinished.emit()
        assert json.loads((tmp_path / "config" / "settings.json").read_text())["values"]["h265_crf"] == 19
        log = (tmp_path / "out" / "advanced_changes.jsonl").read_text()
        assert '"setting": "encoder"' in log
        assert '"setting": "binning_mode"' in log
        window.record_view.session.add_camera("FAKE0001", "m1")
        panel.refresh()
        assert not encoder.isEnabled()
        assert not mode.isEnabled()
    finally:
        ctl.close()
