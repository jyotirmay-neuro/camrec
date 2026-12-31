"""Per-camera essentials used by the next recording in the Record view."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (
    QCheckBox,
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
        intro = QLabel("Recording settings are separate for each camera below and apply to its next recording. "
                       "Sync group members use the one frame rate set on the Record tab; for them choose "
                       "'Trigger In' (wired from the SyncLink trigger output) and 'Exposure Out' (wired to the "
                       "camera's SyncLink feedback pin).")
        intro.setWordWrap(True)
        layout.addWidget(intro)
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

            if info.vendor == "piopsin":
                stream = QComboBox(box)
                stream.setObjectName(f"setup:streamFormat:{info.serial}")
                for text, value in (("Lossless (exact pixels, less network load)", "lossless"),
                                    ("Uncompressed (exact pixels)", "raw"),
                                    ("H.264 (smallest, changes the image)", "h264"),
                                    ("MJPEG (small, changes the image)", "mjpeg")):
                    stream.addItem(text, value)
                stream.setToolTip(schema.get("stream_format").help)
                stream.currentIndexChanged.connect(
                    lambda _i, t=tile, s=stream: t.pending_settings.__setitem__("stream_format", s.currentData()))
                form.addRow("Network stream", stream)
                fields["stream_format"] = stream
                ttl = QCheckBox("Record arms the camera; its TTL line starts and stops the recording", box)
                ttl.setObjectName(f"setup:ttlStart:{info.serial}")
                ttl.setToolTip("Set the line on the camera first, for example: piopsin lines --camera "
                               f"{info.serial} set 17 start-stop-level")
                ttl.toggled.connect(lambda on, t=tile: t.pending_settings.__setitem__("ttl_start", on))
                form.addRow("TTL start", ttl)
                fields["ttl_start"] = ttl

            roi = QLineEdit(box)
            roi.setPlaceholderText("Full sensor; or x,y,width,height")
            roi.setObjectName(f"setup:roi:{info.serial}")
            roi_status = QLabel("", box)
            roi.editingFinished.connect(lambda t=tile, field=roi, status=roi_status: self._set_roi(t, field, status))
            form.addRow("ROI", roi)
            form.addRow("", roi_status)
            fields["roi"] = roi
            self.roi_status = getattr(self, "roi_status", {})
            self.roi_status[info.serial] = roi_status
            tile.roi_changed.connect(self._roi_selected)

            clock = QComboBox(box)
            clock.addItems(("free-run", "external"))
            clock.setToolTip("free-run: the camera times itself. external: each frame waits for a pulse on "
                             "its 'Trigger In' line (choose it below). Sync group members are set "
                             "automatically.")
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
                    lambda _index, t=tile, r=role, s=selector: self._role_chosen(t, r, s.currentData()))
                form.addRow(role.replace("_", " ").title(), selector)
                fields[role] = selector
            role_status = QLabel("", box)
            role_status.setObjectName(f"setup:roleStatus:{info.serial}")
            role_status.setWordWrap(True)
            role_status.setStyleSheet("color: #ffb74d")
            form.addRow("", role_status)
            fields["role_status"] = role_status
            self.controller = controller
            forms.addWidget(box)
            self.controls[info.serial] = box
            self.fields[info.serial] = fields
            tile.group_member.toggled.connect(self._sync_all_fps)
            self._sync_group_fps(tile, fields["fps"], record_view)
        self.record_view = record_view
        record_view.group_rate.valueChanged.connect(self._sync_all_fps)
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
                if "stream_format" in fields:
                    fields["stream_format"].setCurrentIndex(fields["stream_format"].findData(
                        tile.pending_settings.get("stream_format", schema.get("stream_format").default)))
                if "ttl_start" in fields:
                    fields["ttl_start"].setChecked(bool(tile.pending_settings.get("ttl_start")))
                roi = tile.pending_settings.get("roi")
                fields["roi"].setText(",".join(map(str, roi)) if roi else "")
                fields["clock"].setCurrentText(tile.pending_clock)
                for role in ("trigger_in", "exposure_out"):
                    index = fields[role].findData(tile.pending_roles.get(role, ""))
                    fields[role].setCurrentIndex(max(0, index))
            finally:
                del blockers
            self.show_role_status(tile)
            self._sync_group_fps(tile, fields["fps"], record_view)

    def _sync_all_fps(self, *_args):
        for tile in self.record_view.tiles:
            fields = self.fields.get(tile.info.serial)
            if fields is not None:
                self._sync_group_fps(tile, fields["fps"], self.record_view)

    def _roi_selected(self, serial, value):
        fields = self.fields.get(serial)
        if fields is not None:
            self._show_roi_selection(fields["roi"], self.roi_status[serial], value)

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

    def _role_chosen(self, tile, role: str, line: str):
        self._set_role(tile, role, line)
        self.show_role_status(tile)

    def show_role_status(self, tile):
        """Explain at once when the chosen lines will be refused at start."""
        from camrec.controller.camera_session import check_roles
        from camrec.errors import ProfileError

        label = self.fields[tile.info.serial]["role_status"]
        if not tile.pending_roles:
            label.setText("")
            return
        try:
            check_roles(self.controller, tile.info, self.controller.match_descriptor(tile.info),
                        dict(tile.pending_roles))
        except ProfileError as exc:
            text = str(exc)
            if "need L3 qualification" in text:
                text = ("This camera model is not yet qualified for trigger/exposure lines (sync level L3 "
                        "needed), so external triggering and sync groups will be refused. Set both lines to "
                        "'None' to record it independently, or have the rig validated "
                        "(docs/HARDWARE_VALIDATION.md).")
            label.setText(text)
            return
        label.setText("")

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
