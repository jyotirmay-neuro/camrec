"""Per-camera preview appearance, independent of recorded pixel values."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QComboBox, QDoubleSpinBox, QFormLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class DisplayView(QWidget):
    def __init__(self, record_view, parent=None):
        super().__init__(parent)
        self.record_view = record_view
        layout = QVBoxLayout(self)
        self.notice = QLabel("PREVIEW ONLY — brightness, contrast and gamma here change the screen image. "
                             "They do not change the recorded video or camera exposure and gain.", self)
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self.camera = QComboBox(self)
        self.camera.setObjectName("displayCamera")
        layout.addWidget(self.camera)
        form = QFormLayout()
        self.controls = {}
        for key, label, lo, hi, default in (
            ("brightness", "Preview brightness", -100.0, 100.0, 0.0),
            ("contrast", "Preview contrast", 0.5, 2.0, 1.0),
            ("gamma", "Preview gamma", 0.5, 2.0, 1.0),
        ):
            control = QDoubleSpinBox(self)
            control.setObjectName(f"display:{key}")
            control.setRange(lo, hi)
            control.setDecimals(2)
            control.setSingleStep(0.1 if key != "brightness" else 1.0)
            control.setValue(default)
            control.valueChanged.connect(lambda value, name=key: self._changed(name, value))
            form.addRow(label, control)
            self.controls[key] = control
        layout.addLayout(form)
        reset = QPushButton("Reset this camera's preview", self)
        reset.clicked.connect(self.reset)
        layout.addWidget(reset)
        self.state = QLabel(self)
        layout.addWidget(self.state)
        layout.addStretch()
        self.camera.currentIndexChanged.connect(self.refresh)
        record_view.vendor_selector.currentIndexChanged.connect(self.refresh_cameras)
        self.refresh_cameras()

    def _tile(self):
        serial = self.camera.currentData()
        return next((tile for tile in self.record_view.tiles if tile.info.serial == serial), None)

    def refresh_cameras(self, *_args):
        current = self.camera.currentData()
        with QSignalBlocker(self.camera):
            self.camera.clear()
            for tile in self.record_view.tiles:
                self.camera.addItem(f"{tile.info.model} · {tile.info.serial}", tile.info.serial)
            index = self.camera.findData(current)
            self.camera.setCurrentIndex(max(0, index))
        self.refresh()

    def refresh(self, *_args):
        tile = self._tile()
        for key, control in self.controls.items():
            with QSignalBlocker(control):
                control.setValue(getattr(tile, f"display_{key}") if tile else
                                 (0.0 if key == "brightness" else 1.0))
            control.setEnabled(tile is not None)
        self.state.setText("This preview differs from the saved video." if tile and tile.display_adjusted
                           else "Preview appearance matches the unadjusted image.")

    def _changed(self, key, value):
        tile = self._tile()
        if tile is None:
            return
        setattr(tile, f"display_{key}", value)
        tile.update_display_notice()
        self.refresh()

    def reset(self):
        tile = self._tile()
        if tile is None:
            return
        tile.display_brightness = 0.0
        tile.display_contrast = tile.display_gamma = 1.0
        tile.update_display_notice()
        self.refresh()
