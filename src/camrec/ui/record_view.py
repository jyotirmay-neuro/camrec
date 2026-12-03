"""Camera tiles for independent recording."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTime, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)


class CameraTile(QFrame):
    def __init__(self, session, info, parent=None):
        super().__init__(parent)
        self.session = session
        self.info = info
        self.camera = None
        self.pending_settings = {}
        self.pending_codec = None
        self.pending_clock = "free-run"
        self.pending_roles = {}
        self.setObjectName(f"cameraTile:{info.serial}")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"{info.vendor.title()} {info.model}  ·  {info.serial}"))
        self.status = QLabel("Ready")
        layout.addWidget(self.status)
        self.preview = QLabel("Preview appears while recording")
        self.preview.setObjectName(f"preview:{info.serial}")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(320, 180)
        layout.addWidget(self.preview)
        self._last_preview = None
        form = QFormLayout()
        self.subject = QLineEdit()
        self.subject.setObjectName(f"subjectId:{info.serial}")
        self.subject.setPlaceholderText("Subject ID required")
        form.addRow("Subject", self.subject)
        self.mode = QComboBox()
        self.mode.setObjectName(f"durationMode:{info.serial}")
        self.mode.addItems(["Free run", "Fixed duration"])
        self.mode.setCurrentIndex(1)
        form.addRow("Duration", self.mode)
        self.duration = QTimeEdit(QTime(5, 0, 0))
        self.duration.setObjectName(f"durationValue:{info.serial}")
        self.duration.setDisplayFormat("HH:mm:ss")
        self.duration.setTimeRange(QTime(0, 0, 1), QTime(23, 59, 59))
        self.duration.setProperty("maximumSeconds", 24 * 3600)
        self.duration.setProperty("defaultSeconds", 5 * 3600)
        form.addRow("Fixed time", self.duration)
        self.full_day = QCheckBox("Exactly 24 hours")
        self.full_day.setObjectName(f"fullDay:{info.serial}")
        form.addRow("", self.full_day)
        layout.addLayout(form)
        buttons = QHBoxLayout()
        self.record = QPushButton("Record")
        self.record.setObjectName(f"recordButton:{info.serial}")
        self.record.setEnabled(False)
        self.stop = QPushButton("Stop")
        self.stop.setEnabled(False)
        buttons.addWidget(self.record)
        buttons.addWidget(self.stop)
        layout.addLayout(buttons)
        self.subject.textChanged.connect(self._update_enabled)
        self.mode.currentIndexChanged.connect(self._update_duration_enabled)
        self.full_day.toggled.connect(self._update_duration_enabled)
        self.record.clicked.connect(self._start)
        self.stop.clicked.connect(self._stop)

    def _update_enabled(self):
        self.record.setEnabled(bool(self.subject.text().strip()) and not (self.camera and self.camera.is_recording))

    def _update_duration_enabled(self, *_args):
        fixed = self.mode.currentIndex() == 1
        self.duration.setEnabled(fixed and not self.full_day.isChecked())
        self.full_day.setEnabled(fixed)

    def _start(self):
        try:
            if self.camera is None:
                self.camera = self.session.add_camera(self.info.serial, self.subject.text().strip())
                self.subject.setReadOnly(True)
            duration = None if self.mode.currentIndex() == 0 else (
                "24:00:00" if self.full_day.isChecked() else self.duration.time().toString("HH:mm:ss")
            )
            self.camera.configure(duration=duration, codec=self.pending_codec, clock=self.pending_clock,
                                  roles=self.pending_roles, **self.pending_settings)
            self.camera.start()
            self.status.setText("Recording")
            self.record.setEnabled(False)
            self.stop.setEnabled(True)
        except Exception as exc:  # noqa: BLE001 - surface a camera or disk failure on its tile
            self.status.setText(f"Start failed: {exc}")
            self._update_enabled()

    def _stop(self):
        if self.camera:
            self.camera.stop("user")
            self.status.setText("Finishing and verifying…")
            self.stop.setEnabled(False)

    def refresh(self):
        if self.camera is None:
            return
        rec = self.camera.recording
        frame = rec.preview_frame if rec is not None else None
        if frame is not None and frame is not self._last_preview:
            h, w = frame.shape
            image = QImage(frame.data, w, h, frame.strides[0], QImage.Format.Format_Grayscale8).copy()
            self.preview.setPixmap(QPixmap.fromImage(image).scaled(
                self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation))
            self._last_preview = frame
        state = self.camera.state
        if state == "finished":
            rec = self.camera.recording
            verified = bool(rec and rec.result and rec.result.summary.get("joined", {}).get("verified"))
            self.status.setText("Verified" if verified else "Finished; check recording")
            self.stop.setEnabled(False)
            self._update_enabled()
        elif state in ("recording", "stopping", "encoding"):
            self.status.setText(state.capitalize())


class RecordView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.setObjectName("recordView")
        self.controller = controller
        self.session = controller.open_session(vendor="basler")
        layout = QVBoxLayout(self)
        self.tiles = []
        for info in controller.enumerate():
            if info.vendor != "basler":
                continue
            tile = CameraTile(self.session, info)
            self.tiles.append(tile)
            layout.addWidget(tile)
        if not self.tiles:
            layout.addWidget(QLabel("No Basler camera found. Connect a camera, then restart camrec."))
        layout.addStretch()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(200)

    def refresh(self):
        for tile in self.tiles:
            tile.refresh()
