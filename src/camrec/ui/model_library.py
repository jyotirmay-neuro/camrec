"""Camera model library browser and qualification status."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)


class ModelLibraryWindow(QDialog):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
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
        self.compatibility = QPlainTextEdit(self)
        self.compatibility.setObjectName("modelCompatibility")
        self.compatibility.setReadOnly(True)
        self.compatibility.setMaximumHeight(120)
        right.addWidget(self.compatibility)
        self._refresh_compatibility()
        self.camera = QComboBox(self)
        self.camera.setObjectName("modelProbeCamera")
        for info in controller.enumerate():
            self.camera.addItem(f"{info.model} · {info.serial}", info.serial)
        right.addWidget(self.camera)
        buttons = QHBoxLayout()
        self.probe_button = QPushButton("Probe camera", self)
        self.probe_button.clicked.connect(self._probe)
        buttons.addWidget(self.probe_button)
        self.add_button = QPushButton("Add probed model to my library", self)
        self.add_button.setEnabled(False)
        self.add_button.clicked.connect(self._add)
        buttons.addWidget(self.add_button)
        right.addLayout(buttons)
        self._probed_serial = None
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
        descriptor = self.controller.library().get(id_)
        self.details.setPlainText(f"{descriptor.id}  ·  revision {descriptor.revision}\n"
                                  f"Record: {descriptor.level('record')}   Sync: {descriptor.level('sync')}\n\n"
                                  f"{descriptor.get('meta.notes') or ''}")

    def _probe(self):
        serial = self.camera.currentData()
        if not serial:
            self.details.setPlainText("Connect a camera before probing")
            return
        if any(cam.is_recording for session in self.controller.sessions
               for cam in session.cameras.values() if cam.serial == serial):
            self.details.setPlainText("Stop this camera before probing")
            return
        try:
            from camrec.models import probe

            result = probe(serial, env=self.controller.env, library=self.controller.library())
            self._probed_serial = serial
            self.add_button.setEnabled(True)
            lines = [f"{result.info.model} · {serial}", f"Matched: {result.descriptor_id} ({result.match.kind})"]
            lines += [f"{key}: {value}" for key, value in sorted(result.fields.items())]
            lines += [f"Conflict {c.key}: {c.message}" for c in result.conflicts]
            self.details.setPlainText("\n".join(lines))
        except Exception as exc:  # noqa: BLE001 - a probe error belongs in the details pane
            self._probed_serial = None
            self.add_button.setEnabled(False)
            self.details.setPlainText(f"Probe failed: {exc}")

    def _add(self):
        if not self._probed_serial:
            return
        try:
            from camrec.models import UserLibrary

            descriptor = UserLibrary().add_from_probe(self._probed_serial, env=self.controller.env,
                                                      library=self.controller.library())
            lib = self.controller.library()
            lib.reload()
            self._refresh_compatibility()
            ids = lib.ids()
            self.list.clear()
            self.list.addItems(ids)
            self.setProperty("modelIds", [id_.split("/")[-1] for id_ in ids])
            self.list.setCurrentRow(ids.index(descriptor.id))
            self.details.setPlainText(f"Added {descriptor.id} at L1. Review electrical limits and qualify it "
                                      "before assigning sync line roles.")
        except Exception as exc:  # noqa: BLE001 - show duplicate or validation failure without losing the probe
            self.details.setPlainText(f"Could not add model: {exc}")

    def _refresh_compatibility(self):
        rows = ["Connected cameras · sync-device group needs L3 and trigger/feedback lines"]
        for info in self.controller.enumerate():
            try:
                match = self.controller.match_descriptor(info)
                lines = match.descriptor.get("io.lines") or []
                roles = {role for line in lines for role in line.get("allowed_roles", ())}
                ready = match.level("sync") in {"L3", "L4"} and {"trigger_in", "exposure_out"} <= roles
                verdict = "qualified" if ready else "needs sync qualification or line roles"
                rows.append(f"{info.serial} · {info.model}: {match.level('sync')} · {verdict}")
            except Exception as exc:  # noqa: BLE001 - show ambiguous models instead of hiding the window
                rows.append(f"{info.serial} · {info.model}: inspect matching error: {exc}")
        self.compatibility.setPlainText("\n".join(rows))
