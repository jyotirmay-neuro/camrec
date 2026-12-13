"""Idle-camera capability inspection and confirmed, audited raw-node writes."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from camrec.platform import acquire_instance_lock, is_locked


class AdvancedView(QWidget):
    def __init__(self, controller, parent=None, record_view=None):
        super().__init__(parent)
        self.controller = controller
        self.record_view = record_view
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Choose a camera below to inspect its settings and capabilities. "
                                "Session and app defaults are shared."))
        self.camera = QComboBox(self)
        self.camera.setObjectName("advancedCamera")
        layout.addWidget(self.camera)
        if record_view is not None:
            from camrec.ui.advanced_settings import AdvancedSettings

            self.settings_panel = AdvancedSettings(controller, record_view, self.camera, self)
            layout.addWidget(self.settings_panel)
        self.inspect = QPushButton("Inspect camera", self)
        self.inspect.clicked.connect(self._inspect)
        layout.addWidget(self.inspect)
        node_row = QHBoxLayout()
        self.node_name = QLineEdit(self)
        self.node_name.setObjectName("advancedNodeName")
        self.node_name.setPlaceholderText("GenICam node name, e.g. ExposureTime")
        self.read_button = QPushButton("Read node", self)
        self.read_button.clicked.connect(self._read_node)
        node_row.addWidget(self.node_name)
        node_row.addWidget(self.read_button)
        layout.addLayout(node_row)
        write_row = QHBoxLayout()
        self.node_value = QLineEdit(self)
        self.node_value.setObjectName("advancedNodeValue")
        self.node_value.setPlaceholderText("New value; idle camera only")
        self.write_button = QPushButton("Write node…", self)
        self.write_button.clicked.connect(self._write_node)
        write_row.addWidget(self.node_value)
        write_row.addWidget(self.write_button)
        layout.addLayout(write_row)
        self.details = QPlainTextEdit(self)
        self.details.setObjectName("advancedDetails")
        self.details.setReadOnly(True)
        layout.addWidget(self.details)
        self.refresh_cameras()

    def refresh_cameras(self):
        current = self.camera.currentData()
        vendor = self.record_view.session.vendor if self.record_view is not None else None
        with QSignalBlocker(self.camera):
            self.camera.clear()
            for info in self.controller.enumerate():
                if vendor is None or info.vendor == vendor:
                    self.camera.addItem(f"{info.model} · {info.serial}", info.serial)
            self.camera.setCurrentIndex(max(0, self.camera.findData(current)))
        if hasattr(self, "settings_panel"):
            self.settings_panel.refresh()

    def _inspect(self):
        serial = self.camera.currentData()
        if not serial:
            self.details.setPlainText("No camera connected")
            return
        if any(cam.is_recording for session in self.controller.sessions
               for cam in session.cameras.values() if cam.serial == serial):
            self.details.setPlainText("Stop this camera before inspecting its nodes")
            return
        info = next((i for i in self.controller.enumerate() if i.serial == serial), None)
        if info is not None and is_locked(self.controller.camera_lock_path(info)):
            self.details.setPlainText("Stop preview or recording before inspecting this camera")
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

    def _with_handle(self, action):
        serial = self.camera.currentData()
        if not serial:
            raise RuntimeError("No camera connected")
        info = next((i for i in self.controller.enumerate() if i.serial == serial), None)
        if info is None:
            raise RuntimeError(f"Camera {serial} is no longer connected")
        lock = acquire_instance_lock(self.controller.camera_lock_path(info))
        if lock is None:
            raise RuntimeError("Camera is in use; stop recording or preview first")
        handle = None
        try:
            handle = self.controller.driver(info.vendor).open(serial)
            return action(handle)
        finally:
            try:
                if handle is not None:
                    handle.close()
            finally:
                lock.release()

    def _read_node(self):
        name = self.node_name.text().strip()
        if not name:
            self.details.setPlainText("Enter a GenICam node name")
            return
        try:
            node = self._with_handle(lambda handle: handle.raw_node(name))
            if node is None:
                raise RuntimeError(f"{name}: unavailable or unreadable")
            self.details.setPlainText(
                f"{name} = {node.value!r}\nWritable: {node.writable}\n"
                f"Entries: {', '.join(node.entries) or 'n/a'}\n"
                f"Range: {node.min} to {node.max}; increment {node.inc}")
        except Exception as exc:  # noqa: BLE001 - show a driver error in the pane
            self.details.setPlainText(f"Read failed: {exc}")

    @staticmethod
    def _typed_value(text: str, old):
        if isinstance(old, bool):
            if text.lower() not in ("true", "false"):
                raise ValueError("boolean values are true or false")
            return text.lower() == "true"
        if isinstance(old, int):
            return int(text)
        if isinstance(old, float):
            return float(text)
        return text

    def _write_node(self):
        name, value_text = self.node_name.text().strip(), self.node_value.text().strip()
        if not name or not value_text:
            self.details.setPlainText("Enter a node name and a new value")
            return
        answer = QMessageBox.question(
            self, "Write camera node?",
            f"Writing {name} changes the idle camera outside the normal Setup controls. "
            "Check the camera documentation and read back the value afterwards.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            def write(handle):
                before = handle.raw_node(name)
                if before is None or not before.writable:
                    raise RuntimeError(f"{name}: unavailable or not writable")
                value = self._typed_value(value_text, before.value)
                after = handle.write_raw_node(name, value)
                return before.value, after.value

            old, new = self._with_handle(write)
            self._audit_write(name, old, new)
            self.details.setPlainText(f"{name}: {old!r} → {new!r} (read back)")
        except Exception as exc:  # noqa: BLE001 - show a driver or audit error in the pane
            self.details.setPlainText(f"Write failed or audit incomplete: {exc}")

    def _audit_write(self, name, old, new):
        path = self.controller.output_dir / "advanced_changes.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {"at": datetime.now(timezone.utc).isoformat(), "serial": self.camera.currentData(),
                 "node": name, "old": old, "new": new}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self.controller.post_event("raw_node_changed", **entry)
