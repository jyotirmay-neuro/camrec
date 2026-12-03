"""Passive GenICam inspection without changing camera state."""

from __future__ import annotations

from PySide6.QtWidgets import QComboBox, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget


class AdvancedView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Inspect camera capabilities and descriptor conflicts"))
        self.camera = QComboBox(self)
        self.camera.setObjectName("advancedCamera")
        for info in controller.enumerate():
            self.camera.addItem(f"{info.model} · {info.serial}", info.serial)
        layout.addWidget(self.camera)
        self.inspect = QPushButton("Inspect camera", self)
        self.inspect.clicked.connect(self._inspect)
        layout.addWidget(self.inspect)
        self.details = QPlainTextEdit(self)
        self.details.setObjectName("advancedDetails")
        self.details.setReadOnly(True)
        layout.addWidget(self.details)

    def _inspect(self):
        serial = self.camera.currentData()
        if not serial:
            self.details.setPlainText("No camera connected")
            return
        if any(cam.is_recording for session in self.controller.sessions
               for cam in session.cameras.values() if cam.serial == serial):
            self.details.setPlainText("Stop this camera before inspecting its nodes")
            return
        try:
            from camrec.models import probe

            result = probe(serial, env=self.controller.env, library=self.controller.library())
            lines = [f"{result.descriptor_id} ({result.match_kind})"]
            lines += [f"{key}: {value}" for key, value in sorted(result.fields.items())]
            lines += [f"Conflict {c.key}: {c.message}" for c in result.conflicts]
            lines += [f"Warning: {warning}" for warning in result.warnings]
            self.details.setPlainText("\n".join(lines))
        except Exception as exc:  # noqa: BLE001 - a driver error belongs in the inspection pane
            self.details.setPlainText(f"Inspection failed: {exc}")
