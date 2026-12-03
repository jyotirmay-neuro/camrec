"""Setup summary for connected cameras and their descriptors."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


class SetupView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Camera setup"))
        for info in controller.enumerate():
            match = controller.match_descriptor(info)
            layout.addWidget(QLabel(f"{info.serial}  ·  {info.model}  ·  record {match.level('record')}  "
                                    f"·  sync {match.level('sync')}"))
        layout.addStretch()
