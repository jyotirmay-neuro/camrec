"""Per-camera essentials used by the next recording in the Record view."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from camrec.settings import schema
from camrec.ui.setup_tests import SetupTestsView


class SetupView(QWidget):
    def __init__(self, controller, record_view, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Recording settings are separate for each camera below. "
                                "Group members use the one frame rate set in Record."))
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget(scroll)
        forms = QVBoxLayout(content)
        self.controls = {}
        self.fields = {}
        for tile in record_view.tiles:
            info = tile.info
            match = controller.match_descriptor(info)
            box = QGroupBox(f"{info.model} · {info.serial}", content)
            form = QFormLayout(box)
            form.addRow(QLabel(f"Record {match.level('record')} · Sync {match.level('sync')}"))

            codec = QComboBox(box)
            codec.addItems(schema.get("codec").choices)
            codec.setCurrentText(record_view.session.codec)
            codec.currentTextChanged.connect(lambda value, t=tile: setattr(t, "pending_codec", value))
            form.addRow("Codec", codec)
            fields = {"codec": codec}

            for name, label, decimals in (("exposure_us", "Exposure (µs)", 1),
                                          ("gain_db", "Gain (dB)", 2), ("fps", "Frame rate (Hz)", 3)):
                definition = schema.get(name)
                spin = QDoubleSpinBox(box)
                spin.setObjectName(f"setup:{name}:{info.serial}")
                spin.setDecimals(decimals)
                spin.setRange(float(definition.min), float(definition.max))
                spin.setValue(float(definition.default))
                spin.valueChanged.connect(lambda value, t=tile, key=name: t.pending_settings.__setitem__(key, value))
                form.addRow(label, spin)
                fields[name] = spin

            binning = QSpinBox(box)
            binning.setObjectName(f"setup:binning:{info.serial}")
            binning.setRange(1, 4)
            binning.setValue(1)
            binning.valueChanged.connect(lambda value, t=tile: t.pending_settings.__setitem__("binning", value))
            form.addRow("Binning", binning)
            fields["binning"] = binning

            roi = QLineEdit(box)
            roi.setPlaceholderText("Full sensor; or x,y,width,height")
            roi.setObjectName(f"setup:roi:{info.serial}")
            roi_status = QLabel("", box)
            roi.editingFinished.connect(lambda t=tile, field=roi, status=roi_status: self._set_roi(t, field, status))
            form.addRow("ROI", roi)
            form.addRow("", roi_status)
            fields["roi"] = roi
            tile.roi_changed.connect(lambda _serial, value, field=roi, status=roi_status:
                                     self._show_roi_selection(field, status, value))

            clock = QComboBox(box)
            clock.addItems(("free-run", "external"))
            clock.currentTextChanged.connect(lambda value, t=tile: setattr(t, "pending_clock", value))
            form.addRow("Frame clock", clock)
            fields["clock"] = clock

            lines = match.descriptor.get("io.lines") or []
            for role in ("trigger_in", "exposure_out"):
                selector = QComboBox(box)
                selector.addItem("None", "")
                for line in lines:
                    if role in line.get("allowed_roles", ()):  # descriptor controls eligible line names
                        selector.addItem(line["name"], line["name"])
                selector.currentIndexChanged.connect(
                    lambda _index, t=tile, r=role, s=selector: self._set_role(t, r, s.currentData()))
                form.addRow(role.replace("_", " ").title(), selector)
                fields[role] = selector
            forms.addWidget(box)
            self.controls[info.serial] = box
            self.fields[info.serial] = fields
            tile.group_member.toggled.connect(lambda _value, t=tile, spin=fields["fps"]:
                                              self._sync_group_fps(t, spin, record_view))
            record_view.group_rate.valueChanged.connect(lambda _value, t=tile, spin=fields["fps"]:
                                                        self._sync_group_fps(t, spin, record_view))
            self._sync_group_fps(tile, fields["fps"], record_view)
        forms.addStretch()
        scroll.setWidget(content)
        layout.addWidget(scroll)
        layout.addWidget(SetupTestsView(controller, record_view, self))

    def refresh_from_profile(self, record_view):
        """Show the values that will actually be used for the next recording."""
        for tile in record_view.tiles:
            fields = self.fields[tile.info.serial]
            blockers = [QSignalBlocker(widget) for widget in fields.values()]
            try:
                fields["codec"].setCurrentText(tile.pending_codec or record_view.session.codec)
                for name in ("exposure_us", "gain_db", "fps", "binning"):
                    fields[name].setValue(tile.pending_settings.get(name, schema.get(name).default))
                roi = tile.pending_settings.get("roi")
                fields["roi"].setText(",".join(map(str, roi)) if roi else "")
                fields["clock"].setCurrentText(tile.pending_clock)
                for role in ("trigger_in", "exposure_out"):
                    index = fields[role].findData(tile.pending_roles.get(role, ""))
                    fields[role].setCurrentIndex(max(0, index))
            finally:
                del blockers
            self._sync_group_fps(tile, fields["fps"], record_view)

    @staticmethod
    def _sync_group_fps(tile, spin, record_view):
        grouped = tile.group_member.isChecked()
        with QSignalBlocker(spin):
            spin.setValue(record_view.group_rate.value() if grouped else
                          tile.pending_settings.get("fps", schema.get("fps").default))
        spin.setEnabled(not grouped)
        spin.setToolTip("All group cameras use the frame rate shown in Record" if grouped else
                        "Frame rate for this camera's independent recording")

    @staticmethod
    def _show_roi_selection(field, status, value):
        field.setText(",".join(map(str, value)))
        status.setText("Preview crop will apply to the next recording")

    @staticmethod
    def _set_role(tile, role: str, line: str):
        if line:
            tile.pending_roles[role] = line
        else:
            tile.pending_roles.pop(role, None)

    @staticmethod
    def _set_roi(tile, field: QLineEdit, status: QLabel):
        text = field.text().strip()
        if not text:
            tile.pending_settings.pop("roi", None)
            status.setText("Full sensor")
            return
        try:
            values = tuple(int(part.strip()) for part in text.split(","))
            if len(values) != 4 or any(value < 0 for value in values[:2]) or any(value <= 0 for value in values[2:]):
                raise ValueError
        except ValueError:
            status.setText("Enter x,y,width,height with positive width and height")
            return
        tile.pending_settings["roi"] = values
        status.setText("ROI will be applied at start")
