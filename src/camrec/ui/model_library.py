"""Camera model library browser and qualification status."""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QListWidget, QPlainTextEdit, QVBoxLayout


class ModelLibraryWindow(QDialog):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.setObjectName("modelLibraryWindow")
        self.setWindowTitle("Camera model library")
        self.resize(800, 500)
        lib = controller.library()
        ids = lib.ids()
        self.setProperty("modelIds", [id_.split("/")[-1] for id_ in ids])
        layout = QHBoxLayout(self)
        self.list = QListWidget(self)
        self.list.addItems(ids)
        layout.addWidget(self.list, 1)
        right = QVBoxLayout()
        right.addWidget(QLabel("Model details and qualification"))
        self.details = QPlainTextEdit(self)
        self.details.setReadOnly(True)
        right.addWidget(self.details)
        layout.addLayout(right, 2)
        self.list.currentTextChanged.connect(self._show)
        if ids:
            self.list.setCurrentRow(0)

    def _show(self, id_: str):
        if not id_:
            return
        descriptor = self.parent().controller.library().get(id_)
        self.details.setPlainText(f"{descriptor.id}  ·  revision {descriptor.revision}\n"
                                  f"Record: {descriptor.level('record')}   Sync: {descriptor.level('sync')}\n\n"
                                  f"{descriptor.get('meta.notes') or ''}")
