"""Schema-generated controls for settings that the current GUI can apply."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from camrec.settings import schema, store

SESSION_FIELDS = {"encoder", "chunk_minutes", "ram_buffer_bytes"}
CAMERA_FIELDS = {"binning_mode", "rotate_every"}


class AdvancedSettings(QWidget):
    def __init__(self, controller, record_view, camera_selector, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.record_view = record_view
        self.camera_selector = camera_selector
        self.saved = store.load()
        self.widgets = {}
        self.resets = {}
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Session and camera changes apply to the next recording. "
                                "App changes take effect after restarting camrec."))
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget(scroll)
        groups = QVBoxLayout(content)
        for scope, title in (("camera", "Selected camera"), ("session", "Session"),
                             ("app", "App defaults — restart to apply")):
            box = QGroupBox(title, content)
            form = QFormLayout(box)
            for setting in (item for item in schema.SETTINGS if item.advanced and item.scope == scope):
                editor = self._make_editor(setting, box)
                editor.setObjectName(f"advancedSetting:{setting.name}")
                editor.setToolTip(setting.help)
                reset = QPushButton("Reset", box)
                reset.setObjectName(f"advancedReset:{setting.name}")
                reset.clicked.connect(lambda _checked=False, s=setting: self._set(s, s.default))
                row = QHBoxLayout()
                row.addWidget(editor)
                row.addWidget(reset)
                label = f"{setting.name} ({setting.unit})" if setting.unit else setting.name
                form.addRow(label, row)
                self.widgets[setting.name] = editor
                self.resets[setting.name] = reset
                enabled = setting.name in (SESSION_FIELDS | CAMERA_FIELDS) or scope == "app"
                editor.setEnabled(enabled)
                reset.setEnabled(enabled)
                if enabled:
                    if isinstance(editor, QComboBox):
                        editor.currentTextChanged.connect(lambda _value, s=setting: self._changed(s))
                    elif isinstance(editor, (QSpinBox, QDoubleSpinBox)):
                        editor.editingFinished.connect(lambda s=setting: self._changed(s))
                    else:
                        editor.editingFinished.connect(lambda s=setting: self._changed(s))
            groups.addWidget(box)
        groups.addStretch()
        scroll.setWidget(content)
        layout.addWidget(scroll)
        camera_selector.currentIndexChanged.connect(self.refresh)
        record_view.profile_loaded.connect(self.refresh)
        self.refresh()

    @staticmethod
    def _make_editor(setting, parent):
        if setting.type == "enum":
            widget = QComboBox(parent)
            widget.addItems(setting.choices)
        elif setting.type == "int" and setting.max <= 2_147_483_647:
            widget = QSpinBox(parent)
            widget.setRange(int(setting.min), int(setting.max))
        elif setting.type == "float":
            widget = QDoubleSpinBox(parent)
            widget.setDecimals(4)
            widget.setRange(float(setting.min), float(setting.max))
        else:
            widget = QLineEdit(parent)
        return widget

    @staticmethod
    def _value(widget, setting):
        if isinstance(widget, QComboBox):
            return widget.currentText()
        if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            return widget.value()
        return int(widget.text()) if setting.type == "int" else widget.text()

    def _set(self, setting, value):
        widget = self.widgets[setting.name]
        with QSignalBlocker(widget):
            if isinstance(widget, QComboBox):
                widget.setCurrentText(str(value))
            elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
                widget.setValue(value)
            else:
                widget.setText(str(value))
        self._changed(setting)

    def refresh(self, *_args):
        session = self.record_view.session
        serial = self.camera_selector.currentData()
        tile = next((item for item in self.record_view.tiles if item.info.serial == serial), None)
        for setting in schema.SETTINGS:
            if not setting.advanced:
                continue
            widget = self.widgets[setting.name]
            if setting.name in SESSION_FIELDS:
                value = getattr(session, setting.name)
                unlocked = not session.cameras and session.folder is None
            elif setting.name in CAMERA_FIELDS and tile is not None:
                value = tile.pending_settings.get(setting.name, setting.default)
                unlocked = tile.camera is None and serial not in session.cameras
            elif setting.scope == "app":
                value = self.saved.get(setting.name)
                unlocked = True
            else:
                value = setting.default
                unlocked = False
            with QSignalBlocker(widget):
                if isinstance(widget, QComboBox):
                    widget.setCurrentText(str(value))
                elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
                    widget.setValue(value)
                else:
                    widget.setText(str(value))
            can_edit = unlocked and (setting.name in (SESSION_FIELDS | CAMERA_FIELDS)
                                     or setting.scope == "app")
            widget.setEnabled(can_edit)
            self.resets[setting.name].setEnabled(can_edit and value != setting.default)
            widget.setStyleSheet("font-weight: bold" if value != setting.default else "")

    def _changed(self, setting):
        widget = self.widgets[setting.name]
        try:
            value = schema.validate(setting.name, self._value(widget, setting))
            if setting.name == "rotate_every":
                from camrec.settings.profiles import _ROTATE_RE

                value = str(value).strip()
                if not _ROTATE_RE.match(value):
                    raise ValueError("rotate_every: use 'off', hours such as '6h', or a time such as 'at 07:00'")
            if setting.name in SESSION_FIELDS:
                session = self.record_view.session
                if session.cameras or session.folder is not None:
                    raise ValueError("session settings are locked after recording starts")
                old = getattr(session, setting.name)
                serial = None
                if old != value:
                    self._audit(setting.name, serial, old, value)
                setattr(session, setting.name, value)
            elif setting.name in CAMERA_FIELDS:
                serial = self.camera_selector.currentData()
                tile = next((item for item in self.record_view.tiles if item.info.serial == serial), None)
                if tile is None or tile.camera is not None or serial in self.record_view.session.cameras:
                    raise ValueError("camera settings are locked after recording starts")
                old = tile.pending_settings.get(setting.name, setting.default)
                if old != value:
                    self._audit(setting.name, serial, old, value)
                if value == setting.default:
                    tile.pending_settings.pop(setting.name, None)
                else:
                    tile.pending_settings[setting.name] = value
            elif setting.scope == "app":
                serial = None
                old = self.saved.get(setting.name)
                self.saved.set(setting.name, value)
                store.save(self.saved)
                if old != value:
                    self._audit(setting.name, serial, old, value)
                parent = self.parent()
                if hasattr(parent, "details"):
                    parent.details.setPlainText(f"{setting.name} saved; restart camrec to apply")
            else:
                raise ValueError("this setting is not wired to the recorder yet")
            self.refresh()
        except (OSError, ValueError, TypeError) as exc:
            self.refresh()
            parent = self.parent()
            if hasattr(parent, "details"):
                parent.details.setPlainText(f"Setting failed: {exc}")

    def _audit(self, name, serial, old, new):
        path = self.controller.output_dir / "advanced_changes.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {"at": datetime.now(timezone.utc).isoformat(), "serial": serial,
                 "setting": name, "old": old, "new": new}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self.controller.post_event("advanced_setting_changed", **entry)
