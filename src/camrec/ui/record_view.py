"""Camera tiles for independent recording."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from camrec.drivers import base
from camrec.errors import ProfileError
from camrec.paths import config_dir
from camrec.platform import acquire_instance_lock
from camrec.settings import schema
from camrec.settings.profiles import CameraConfig, GroupConfig, Profile, SessionConfig, load_profile, save_profile

STARTER_PRESETS = (
    ("Starter: exact image (FFV1)", "FFV1"),
    ("Starter: smaller 8-bit video (H.265)", "H265"),
)


class CropPreview(QLabel):
    """Select a sensor area over a live, letterboxed preview."""

    selected = Signal(float, float, float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.selection_enabled = False
        self._start: QPoint | None = None
        self._end: QPoint | None = None

    def _image_rect(self) -> QRect:
        pixmap = self.pixmap()
        if pixmap is None or pixmap.isNull():
            return QRect()
        return QRect((self.width() - pixmap.width()) // 2,
                     (self.height() - pixmap.height()) // 2,
                     pixmap.width(), pixmap.height())

    def mousePressEvent(self, event):  # noqa: N802 - Qt API
        point = event.position().toPoint()
        if (self.selection_enabled and event.button() == Qt.MouseButton.LeftButton
                and self._image_rect().contains(point)):
            self._start = self._end = point
            self.update()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802 - Qt API
        if self._start is not None:
            self._end = event.position().toPoint()
            self.update()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt API
        if self._start is None or event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        bounds = self._image_rect()
        area = QRect(self._start, event.position().toPoint()).normalized().intersected(bounds)
        self._start = self._end = None
        self.update()
        if area.width() < 8 or area.height() < 8 or bounds.isEmpty():
            return
        self.selected.emit((area.left() - bounds.left()) / bounds.width(),
                           (area.top() - bounds.top()) / bounds.height(),
                           area.width() / bounds.width(), area.height() / bounds.height())

    def paintEvent(self, event):  # noqa: N802 - Qt API
        super().paintEvent(event)
        if self._start is not None and self._end is not None:
            area = QRect(self._start, self._end).normalized().intersected(self._image_rect())
            painter = QPainter(self)
            painter.setPen(QPen(QColor("#ffe066"), 2, Qt.PenStyle.DashLine))
            painter.drawRect(area)


class CameraTile(QFrame):
    roi_changed = Signal(str, tuple)

    def __init__(self, session, info, parent=None):
        super().__init__(parent)
        self.session = session
        self.info = info
        self.camera = None
        self.pending_settings = {}
        self.pending_codec = None
        self.pending_clock = "free-run"
        self.pending_roles = {}
        self.display_brightness = 0.0
        self.display_contrast = 1.0
        self.display_gamma = 1.0
        self.setObjectName(f"cameraTile:{info.serial}")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"{info.vendor.title()} {info.model}  ·  {info.serial}"))
        self.status = QLabel("Ready")
        self.status.setObjectName(f"stateChip:{info.serial}")
        layout.addWidget(self.status)
        self.display_notice = QLabel("", self)
        self.display_notice.setObjectName(f"displayNotice:{info.serial}")
        self.display_notice.setStyleSheet("color: #ffe066; font-weight: bold")
        self.display_notice.hide()
        layout.addWidget(self.display_notice)
        self.preview = CropPreview(self)
        self.preview.setText("Preview is off")
        self.preview.setObjectName(f"preview:{info.serial}")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(320, 180)
        self.preview.setToolTip("Start Preview, then drag a rectangle to crop the next recording")
        layout.addWidget(self.preview)
        self.crop_tip = QLabel("Tip: drag over a live preview to choose a smaller recording area.")
        layout.addWidget(self.crop_tip)
        self._last_preview = None
        self._preview_roi = None
        self.preview.selected.connect(self._apply_crop)
        self._preview_handle = None
        self._preview_lock = None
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
        self.group_member = QCheckBox("Record in sync group")
        self.group_member.setObjectName(f"groupMember:{info.serial}")
        self.group_member.toggled.connect(self._update_enabled)
        form.addRow("", self.group_member)
        layout.addLayout(form)
        buttons = QGridLayout()
        self.buttons_layout = buttons
        self.record = QPushButton("Record")
        self.record.setObjectName(f"recordButton:{info.serial}")
        self.record.setEnabled(False)
        self.stop = QPushButton("Stop")
        self.stop.setEnabled(False)
        self.popout = QPushButton("Pop out")
        self.preview_button = QPushButton("Preview")
        self.preview_button.setObjectName(f"previewButton:{info.serial}")
        self.popout.setObjectName(f"popoutButton:{info.serial}")
        for index, button in enumerate((self.preview_button, self.record, self.stop, self.popout)):
            buttons.addWidget(button, 0, index)
        layout.addLayout(buttons)
        self.subject.textChanged.connect(self._update_enabled)
        self.mode.currentIndexChanged.connect(self._update_duration_enabled)
        self.full_day.toggled.connect(self._update_duration_enabled)
        self.record.clicked.connect(self._start)
        self.stop.clicked.connect(self._stop)
        self.preview_button.clicked.connect(self._toggle_preview)

    def set_compact(self, compact: bool):
        if compact:
            self.preview.setMinimumSize(220, 135)
        else:
            self.preview.setMinimumSize(320, 180)
        self.crop_tip.setVisible(not compact)
        for index, button in enumerate((self.preview_button, self.record, self.stop, self.popout)):
            self.buttons_layout.removeWidget(button)
            self.buttons_layout.addWidget(button, index // 2 if compact else 0,
                                          index % 2 if compact else index)

    @property
    def display_adjusted(self) -> bool:
        return (abs(self.display_brightness) > 1e-9 or
                abs(self.display_contrast - 1.0) > 1e-9 or
                abs(self.display_gamma - 1.0) > 1e-9)

    def update_display_notice(self):
        adjusted = self.display_adjusted
        self.display_notice.setText("DISPLAY ONLY: saved video uses original pixels" if adjusted else "")
        self.display_notice.setVisible(adjusted)

    def _toggle_preview(self):
        if self._preview_handle is not None:
            self.stop_preview()
            return
        if self.camera and self.camera.is_recording:
            return
        controller = self.session.controller
        lock = acquire_instance_lock(controller.camera_lock_path(self.info))
        if lock is None:
            self.status.setText("Camera is in use; preview unavailable")
            return
        handle = None
        try:
            lock.write_text(f"preview pid={os.getpid()}\n")
            handle = controller.driver(self.info.vendor).open(self.info.serial)
            violations = handle.lock_fixed()
            if violations:
                raise RuntimeError("camera did not accept fixed settings: " + "; ".join(violations))
            s = self.pending_settings
            b = int(s.get("binning", 1))
            applied = handle.apply(base.ImageSettings(
                exposure_us=float(s.get("exposure_us", schema.get("exposure_us").default)),
                gain_db=float(s.get("gain_db", schema.get("gain_db").default)),
                fps=float(s["fps"]) if s.get("fps") is not None else None,
                binning=(b, b), binning_mode=s.get("binning_mode", schema.get("binning_mode").default),
                roi=tuple(s["roi"]) if s.get("roi") else None,
                pixel_format=s.get("pixel_format", "Mono8")))
            if applied.values.get("pixel_format") != s.get("pixel_format", "Mono8"):
                raise RuntimeError("preview pixel format was not accepted")
            handle.configure_io(base.IoConfig(clock="free-run"))
            handle.start(16 << 20)
            self._preview_handle = handle
            self._preview_lock = lock
            self._preview_roi = tuple(int(v) for v in applied.values["roi"])
            self.preview.selection_enabled = True
            self.preview.setCursor(Qt.CursorShape.CrossCursor)
            self.preview_button.setText("Stop preview")
            self.status.setText("Previewing")
        except Exception as exc:  # noqa: BLE001 - show the camera error on its tile
            try:
                if handle is not None:
                    handle.close()
            finally:
                lock.release()
            self.status.setText(f"Preview failed: {exc}")

    def stop_preview(self):
        handle, self._preview_handle = self._preview_handle, None
        lock, self._preview_lock = self._preview_lock, None
        try:
            if handle is not None:
                try:
                    handle.stop()
                except Exception:  # noqa: BLE001 - a removed camera can reject stop
                    pass
                try:
                    handle.close()
                except Exception:  # noqa: BLE001 - still release the camera lock
                    pass
        finally:
            if lock is not None:
                lock.release()
        self.preview_button.setText("Preview")
        self.preview.selection_enabled = False
        self.preview.setCursor(Qt.CursorShape.ArrowCursor)
        self.preview.setText("Preview is off")
        self._last_preview = None

    def _apply_crop(self, fx: float, fy: float, fw: float, fh: float):
        if self._preview_handle is None or self._preview_roi is None:
            return
        ox, oy, width, height = self._preview_roi
        x = ox + round(fx * width)
        y = oy + round(fy * height)
        w = min(width - (x - ox), max(16, round(fw * width)))
        h = min(height - (y - oy), max(16, round(fh * height)))
        self.pending_settings["roi"] = (x, y, w, h)
        self.roi_changed.emit(self.info.serial, (x, y, w, h))
        self.status.setText(f"Selected {w} × {h} crop; updating preview…")
        QTimer.singleShot(0, self._restart_cropped_preview)

    def _restart_cropped_preview(self):
        if self._preview_handle is not None:
            self.stop_preview()
            self._toggle_preview()

    def _update_enabled(self):
        self.record.setEnabled(bool(self.subject.text().strip()) and not self.group_member.isChecked()
                               and not (self.camera and self.camera.is_recording))

    def _update_duration_enabled(self, *_args):
        fixed = self.mode.currentIndex() == 1
        self.duration.setEnabled(fixed and not self.full_day.isChecked())
        self.full_day.setEnabled(fixed)

    def _start(self):
        if self.group_member.isChecked():
            self.status.setText("Use Start group for this camera")
            return
        try:
            self.stop_preview()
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
            self.preview_button.setEnabled(False)
        except Exception as exc:  # noqa: BLE001 - surface a camera or disk failure on its tile
            self.status.setText(f"Start failed: {exc}")
            self._update_enabled()

    def _stop(self):
        if self.camera:
            self.camera.stop("user")
            self.status.setText("Finishing and verifying…")
            self.stop.setEnabled(False)

    def refresh(self):
        if self._preview_handle is not None:
            try:
                frame = self._preview_handle.retrieve(0.05)
                if isinstance(frame, base.Frame):
                    try:
                        arr = frame.pixels
                        step = max(1, int(np.ceil(max(arr.shape) / 640)))
                        self._show_preview(np.array(arr[::step, ::step], copy=True, order="C"))
                    finally:
                        frame.release()
            except Exception as exc:  # noqa: BLE001 - a disconnected camera ends preview
                self.stop_preview()
                self.status.setText(f"Preview stopped: {exc}")
            return
        if self.camera is None:
            return
        rec = self.camera.recording
        frame = rec.preview_frame if rec is not None else None
        if frame is not None and frame is not self._last_preview:
            self._show_preview(frame)
            self._last_preview = frame
        state = self.camera.state
        if state == "finished":
            rec = self.camera.recording
            verified = bool(rec and rec.results and
                            all(result.summary.get("joined", {}).get("verified") for result in rec.results))
            self.status.setText("Verified" if verified else "Finished; check recording")
            self.stop.setEnabled(False)
            self.preview_button.setEnabled(True)
            self._update_enabled()
        elif state in ("recording", "stopping", "encoding"):
            self.status.setText(state.capitalize())

    def _show_preview(self, frame):
        if frame.dtype == np.uint16:
            bits = int(self.camera.recording.pixel.significant_bits) if self.camera and self.camera.recording else 16
            frame = np.ascontiguousarray((frame >> max(0, bits - 8)).astype(np.uint8))
        h, w = frame.shape[:2]
        if frame.ndim == 3 and frame.shape[2] == 3:
            fmt = QImage.Format.Format_BGR888 if self.pending_settings.get("pixel_format") == "BGR8" else QImage.Format.Format_RGB888
        else:
            fmt = QImage.Format.Format_Grayscale8
        if self.display_adjusted:
            values = frame.astype(np.float32) / 255.0
            values = np.power(values, 1.0 / self.display_gamma)
            values = (values - 0.5) * self.display_contrast + 0.5 + self.display_brightness / 100.0
            frame = np.clip(values * 255.0, 0, 255).astype(np.uint8)
        image = QImage(frame.data, w, h, frame.strides[0], fmt).copy()
        self.preview.setPixmap(QPixmap.fromImage(image).scaled(
            self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation))


class RecordView(QWidget):
    profile_loaded = Signal()

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.setObjectName("recordView")
        self.controller = controller
        self._devices = controller.enumerate()
        vendors = {info.vendor for info in self._devices if info.vendor in ("basler", "flir")}
        initial_vendor = "basler" if "basler" in vendors or not vendors else "flir"
        self.session = controller.open_session(vendor=initial_vendor)
        layout = QVBoxLayout(self)
        self.tiles = []
        self.popouts = {}
        self._profile_serials = None
        self._group = None
        self._group_error = None
        self._group_done = threading.Event()
        controls = QHBoxLayout()
        self.vendor_selector = QComboBox(self)
        self.vendor_selector.setObjectName("vendorSelector")
        self.vendor_selector.addItem("Basler", "basler")
        self.vendor_selector.addItem("Teledyne FLIR", "flir")
        self.vendor_selector.setCurrentIndex(self.vendor_selector.findData(initial_vendor))
        self.profile_name = QLabel("Profile: custom", self)
        self.profile_name.setObjectName("recordProfile")
        self.profile_selector = QComboBox(self)
        self.profile_selector.setObjectName("profileSelector")
        self.profile_selector.addItem("Custom", None)
        self._refresh_profiles()
        self.load_profile_button = QPushButton("Load profile…", self)
        self.load_profile_button.setObjectName("loadProfileButton")
        self.save_profile_button = QPushButton("Save profile…", self)
        self.save_profile_button.setObjectName("saveProfileButton")
        self.record_all = QPushButton("Record all", self)
        self.record_all.setObjectName("recordAllButton")
        self.stop_all = QPushButton("Stop all", self)
        self.stop_all.setObjectName("stopAllButton")
        for widget in (self.vendor_selector, self.profile_name, self.profile_selector, self.load_profile_button, self.save_profile_button,
                       self.record_all, self.stop_all):
            controls.addWidget(widget)
        layout.addLayout(controls)
        self.session_folder = QLabel(f"Session folder: {controller.output_dir / self.session.name}", self)
        self.session_folder.setObjectName("sessionFolder")
        layout.addWidget(self.session_folder)
        group_row = QHBoxLayout()
        self.group_device = QLineEdit(self)
        self.group_device.setObjectName("groupDevice")
        self.group_device.setPlaceholderText("SyncLink device URL")
        self.group_rate = QDoubleSpinBox(self)
        self.group_rate.setObjectName("groupRate")
        self.group_rate.setRange(0.1, 500.0)
        self.group_rate.setValue(30.0)
        self.group_duration = QTimeEdit(QTime(5, 0, 0), self)
        self.group_duration.setObjectName("groupDuration")
        self.group_duration.setDisplayFormat("HH:mm:ss")
        self.group_duration.setTimeRange(QTime(0, 0, 1), QTime(23, 59, 59))
        self.group_full_day = QCheckBox("24 h", self)
        self.group_start = QPushButton("Start group", self)
        self.group_start.setObjectName("startGroupButton")
        self.group_stop = QPushButton("Stop group", self)
        self.group_stop.setObjectName("stopGroupButton")
        self.group_stop.setEnabled(False)
        for widget in (QLabel("Sync device"), self.group_device, QLabel("Hz"), self.group_rate,
                       QLabel("Duration"), self.group_duration, self.group_full_day,
                       self.group_start, self.group_stop):
            group_row.addWidget(widget)
        layout.addLayout(group_row)
        self.group_status = QLabel("Select group cameras and their line roles in Setup", self)
        self.group_status.setObjectName("groupStatus")
        layout.addWidget(self.group_status)
        self.group_start.clicked.connect(self._start_group)
        self.group_stop.clicked.connect(self._stop_group)
        self.vendor_selector.currentIndexChanged.connect(self._switch_vendor)
        self.load_profile_button.clicked.connect(self._choose_profile)
        self.profile_selector.currentIndexChanged.connect(self._select_profile)
        self.save_profile_button.clicked.connect(self._save_profile)
        self.record_all.clicked.connect(self._record_all)
        self.stop_all.clicked.connect(self._stop_all)
        self.tiles_scroll = QScrollArea(self)
        self.tiles_scroll.setWidgetResizable(True)
        self.tiles_content = QWidget(self.tiles_scroll)
        self.tiles_layout = QGridLayout(self.tiles_content)
        self.tiles_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.tiles_scroll.setWidget(self.tiles_content)
        layout.addWidget(self.tiles_scroll, 1)
        self._populate_tiles()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(200)

    def _populate_tiles(self):
        while self.tiles_layout.count():
            item = self.tiles_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                if isinstance(widget, CameraTile):
                    widget.stop_preview()
                widget.deleteLater()
        self.tiles = []
        devices = [info for info in self._devices if info.vendor == self.session.vendor]
        self.tile_columns = min(3, max(1, len(devices)))
        for info in devices:
            if info.vendor == self.session.vendor:
                tile = CameraTile(self.session, info, self.tiles_content)
                tile.set_compact(self.tile_columns > 1)
                tile.popout.clicked.connect(lambda _checked=False, t=tile: self._pop_out(t))
                self.tiles.append(tile)
                index = len(self.tiles) - 1
                self.tiles_layout.addWidget(tile, index // self.tile_columns, index % self.tile_columns)
        if not self.tiles:
            self.tiles_layout.addWidget(QLabel(f"No {self.session.vendor.title()} camera found. "
                                               "Connect a camera, then restart camrec."), 0, 0)

    def _switch_vendor(self, index):
        vendor = self.vendor_selector.itemData(index)
        if not vendor or vendor == self.session.vendor:
            return
        if self.session.cameras or self.session.folder is not None:
            self.vendor_selector.blockSignals(True)
            self.vendor_selector.setCurrentIndex(self.vendor_selector.findData(self.session.vendor))
            self.vendor_selector.blockSignals(False)
            self.profile_name.setText("Camera vendor is locked after recording starts")
            return
        self.session = self.controller.open_session(vendor=vendor)
        self._profile_serials = None
        self._group = None
        for dialog in list(self.popouts.values()):
            dialog.close()
        self.popouts.clear()
        self._populate_tiles()
        self.session_folder.setText(f"Session folder: {self.controller.output_dir / self.session.name}")

    def refresh(self):
        for tile in self.tiles:
            tile.refresh()
        if self.session.folder is not None:
            self.session_folder.setText(f"Session folder: {self.session.folder}")
        self.stop_all.setEnabled(any(t.camera and t.camera.is_recording for t in self.tiles))
        self.group_stop.setEnabled(bool(self._group and not self._group_done.is_set()))
        if self._group_done.is_set() and self._group_error is not None:
            self.group_status.setText(f"Group failed: {self._group_error}")
        elif self._group_done.is_set() and self._group is not None:
            self.group_status.setText("Group finished; check each camera's verification status")

    def _record_all(self):
        selected = [t for t in self.tiles if self._profile_serials is None
                    or t.info.serial in self._profile_serials]
        missing = [t.info.serial for t in selected
                   if not t.subject.text().strip() and not (t.camera and t.camera.is_recording)]
        if missing:
            self.profile_name.setText(f"Subject ID required: {', '.join(missing)}")
            return
        if any(tile.group_member.isChecked() for tile in selected) and self._group is None:
            if not self._start_group():
                return
        for tile in selected:
            if not tile.group_member.isChecked() and not (tile.camera and tile.camera.is_recording):
                tile._start()

    def _stop_all(self):
        if self._group is not None and not self._group_done.is_set():
            self._stop_group()
        for tile in self.tiles:
            if tile.camera and tile.camera.is_recording and not (self._group and tile.group_member.isChecked()):
                tile._stop()

    def _group_duration_value(self):
        return "24:00:00" if self.group_full_day.isChecked() else self.group_duration.time().toString("HH:mm:ss")

    def _start_group(self):
        members = [tile for tile in self.tiles if tile.group_member.isChecked()]
        if self._group is not None:
            self.group_status.setText("This group has already started in this session")
            return False
        if not members or not self.group_device.text().strip():
            self.group_status.setText("Select group cameras and enter a SyncLink device URL")
            return False
        if any(not tile.subject.text().strip() for tile in members):
            self.group_status.setText("Every group camera needs a subject ID")
            return False
        if any(tile.camera is not None for tile in members):
            self.group_status.setText("A selected camera is already in this session")
            return False
        if any(not tile.pending_roles.get("trigger_in") or not tile.pending_roles.get("exposure_out")
               for tile in members):
            self.group_status.setText("Set trigger in and exposure out lines for every group camera in Setup")
            return False
        group = None
        try:
            for tile in members:
                tile.stop_preview()
                camera = self.session.add_camera(tile.info.serial, tile.subject.text().strip())
                tile.camera = camera
                tile.subject.setReadOnly(True)
                settings = dict(tile.pending_settings)
                settings["fps"] = self.group_rate.value()
                camera.configure(duration=self._group_duration_value(), codec=tile.pending_codec,
                                 clock="sync-device", roles=tile.pending_roles, **settings)
            group = self.session.create_group([tile.info.serial for tile in members], clock="sync-device",
                                              sync_device=self.group_device.text().strip(),
                                              rate_hz=self.group_rate.value())
            group.start(duration=self._group_duration_value())
            self._group = group
            self.group_status.setText("Group recording")
            self.group_start.setEnabled(False)
            for tile in members:
                tile.group_member.setEnabled(False)
            self._group_done.clear()
            threading.Thread(target=self._wait_group, name="Group-finish", daemon=True).start()
            return True
        except Exception as exc:  # noqa: BLE001 - show camera/SyncLink errors without a modal dialog
            active = any(tile.camera and tile.camera.recording is not None for tile in members)
            if active:
                for tile in members:
                    if tile.camera and tile.camera.is_recording:
                        tile.camera.stop("error")
            else:
                for tile in members:
                    if tile.camera is not None:
                        self.session.cameras.pop(tile.info.serial, None)
                        tile.camera = None
                        tile.subject.setReadOnly(False)
                        tile._update_enabled()
                if group is not None:
                    self.session.groups.remove(group)
            self.group_status.setText(f"Group start failed: {exc}")
            return False

    def _wait_group(self):
        try:
            self._group.wait_finished(timeout=None)
        except Exception as exc:  # noqa: BLE001 - shown by refresh on the Qt thread
            self._group_error = exc
        finally:
            self._group_done.set()

    def _stop_group(self):
        if self._group is None:
            return
        stop_error = None
        try:
            self._group.device.stop()
        except Exception as exc:  # noqa: BLE001 - camera stops still proceed
            stop_error = exc
            self._group_error = exc
        for camera in self._group.cameras:
            if camera.is_recording:
                camera.stop("user")
        self.group_status.setText(f"Sync device stop failed: {stop_error}" if stop_error
                                  else "Group stopping and verifying")

    def _choose_profile(self):
        path, _filter = QFileDialog.getOpenFileName(self, "Load experiment profile",
                                                     str(config_dir() / "profiles"), "TOML profiles (*.toml)")
        if path:
            self.load_profile(Path(path))

    def _refresh_profiles(self):
        folder = config_dir() / "profiles"
        selected = self.profile_selector.currentData()
        self.profile_selector.blockSignals(True)
        self.profile_selector.clear()
        self.profile_selector.addItem("Custom", None)
        for label, codec in STARTER_PRESETS:
            self.profile_selector.addItem(label, f"starter:{codec}")
        for path in sorted(folder.glob("*.toml")):
            self.profile_selector.addItem(path.stem, path)
        index = self.profile_selector.findData(selected)
        self.profile_selector.setCurrentIndex(max(0, index))
        self.profile_selector.blockSignals(False)

    def _select_profile(self, index):
        path = self.profile_selector.itemData(index)
        if isinstance(path, str) and path.startswith("starter:"):
            if self.session.cameras or self.session.folder is not None:
                self.profile_name.setText("Presets are locked after the first camera starts")
                return
            codec = path.split(":", 1)[1]
            self.session.codec = codec
            for tile in self.tiles:
                tile.pending_codec = codec
            self._profile_serials = None
            self.profile_name.setText(f"Preset: {self.profile_selector.itemText(index)}")
            self.profile_loaded.emit()
        elif path is not None:
            self.load_profile(path)
        else:
            self._profile_serials = None
            self.profile_name.setText("Profile: custom")

    def load_profile(self, path: Path):
        """Apply a complete profile while the session is still idle."""
        if self.session.cameras or self.session.folder is not None:
            self.profile_name.setText("Profiles are locked after the first camera starts")
            return False
        try:
            profile = load_profile(path)
            if profile.session.route and profile.session.route != {"basler": "pylon", "flir": "gentl"}.get(
                    profile.session.vendor):
                raise ValueError("this profile uses an alternate camera route; run it with camrec record")
            if len(profile.groups) > 1:
                raise ValueError("the GUI supports one sync group per session")
            if profile.session.vendor != self.session.vendor:
                index = self.vendor_selector.findData(profile.session.vendor)
                if index < 0:
                    raise ValueError(f"profile vendor {profile.session.vendor} is unsupported")
                self.vendor_selector.setCurrentIndex(index)
            known = {tile.info.serial: tile for tile in self.tiles}
            missing = [camera.serial for camera in profile.cameras if camera.serial not in known]
            if missing:
                raise ValueError(f"profile cameras are not connected: {', '.join(missing)}")
            if profile.groups:
                group = profile.groups[0]
                if not 0 < group.rate_hz <= 500:
                    raise ValueError("group rate must be between 0 and 500 Hz")
                group_cameras = {camera.serial: camera for camera in profile.cameras}
                if any(serial not in group_cameras for serial in group.cameras):
                    raise ValueError("every group member needs a camera entry")
                duration = group.duration or group_cameras[group.cameras[0]].duration
                if duration is None:
                    raise ValueError("group profile needs a fixed duration")
            if profile.session.output_dir:
                self.controller.output_dir = Path(profile.session.output_dir)
            self.session.codec = profile.session.codec
            self.session.encoder = profile.session.encoder
            self.session.chunk_minutes = profile.session.chunk_minutes
            self.session.ram_buffer_bytes = profile.session.ram_buffer_bytes
            for tile in self.tiles:
                tile.subject.clear()
                tile.pending_settings.clear()
                tile.pending_codec = None
                tile.pending_clock = "free-run"
                tile.pending_roles.clear()
                tile.group_member.setChecked(False)
            for camera in profile.cameras:
                tile = known[camera.serial]
                tile.subject.setText(camera.subject_id)
                tile.pending_settings = dict(camera.settings)
                tile.pending_clock = camera.clock
                tile.pending_roles = dict(camera.roles)
                if camera.duration is None:
                    tile.mode.setCurrentIndex(0)
                else:
                    total = int(camera.duration.total_seconds())
                    tile.mode.setCurrentIndex(1)
                    tile.full_day.setChecked(total == 24 * 3600)
                    if total < 24 * 3600:
                        tile.duration.setTime(QTime(total // 3600, total // 60 % 60, total % 60))
            if profile.groups:
                group = profile.groups[0]
                self.group_device.setText(group.sync_device)
                self.group_rate.setValue(group.rate_hz)
                total = int(duration.total_seconds())
                self.group_full_day.setChecked(total == 24 * 3600)
                if total < 24 * 3600:
                    self.group_duration.setTime(QTime(total // 3600, total // 60 % 60, total % 60))
                for serial in group.cameras:
                    known[serial].group_member.setChecked(True)
            self._profile_serials = {camera.serial for camera in profile.cameras}
            self.profile_name.setText(f"Profile: {path.name}")
            self._refresh_profiles()
            index = self.profile_selector.findData(path)
            if index >= 0:
                self.profile_selector.blockSignals(True)
                self.profile_selector.setCurrentIndex(index)
                self.profile_selector.blockSignals(False)
            self.session_folder.setText(f"Session folder: {self.controller.output_dir / self.session.name}")
            self.profile_loaded.emit()
            return True
        except (OSError, ValueError, ProfileError) as exc:
            self.profile_name.setText(f"Profile failed: {exc}")
            return False

    def _save_profile(self):
        if self.session.cameras or self.session.folder is not None:
            self.profile_name.setText("Profiles are locked after the first camera starts")
            return
        (config_dir() / "profiles").mkdir(parents=True, exist_ok=True)
        path, _filter = QFileDialog.getSaveFileName(self, "Save experiment profile",
                                                     str(config_dir() / "profiles" / "experiment.toml"),
                                                     "TOML profiles (*.toml)")
        if not path:
            return
        try:
            cameras = []
            for tile in self.tiles:
                subject = tile.subject.text().strip()
                if not subject:
                    continue
                duration = None if tile.mode.currentIndex() == 0 else (
                    "24:00:00" if tile.full_day.isChecked() else tile.duration.time().toString("HH:mm:ss"))
                cameras.append(CameraConfig(tile.info.serial, subject, schema.parse_duration(duration or "free"),
                                            clock=tile.pending_clock, settings=dict(tile.pending_settings),
                                            roles=dict(tile.pending_roles)))
            if not cameras:
                raise ValueError("set a subject ID for at least one camera")
            codecs = {tile.pending_codec or self.session.codec for tile in self.tiles
                      if tile.subject.text().strip()}
            if len(codecs) > 1:
                raise ValueError("profile format needs one codec for all cameras")
            codec = codecs.pop()
            selected_group = [tile.info.serial for tile in self.tiles if tile.group_member.isChecked()]
            groups = []
            if selected_group:
                if any(serial not in {camera.serial for camera in cameras} for serial in selected_group):
                    raise ValueError("every group camera needs a subject ID")
                if not self.group_device.text().strip():
                    raise ValueError("enter the SyncLink device URL before saving a group")
                groups.append(GroupConfig(selected_group, "sync-device", self.group_rate.value(),
                                          sync_device=self.group_device.text().strip(),
                                          duration=schema.parse_duration(self._group_duration_value())))
            profile = Profile(SessionConfig(self.session.vendor, codec=codec,
                                            encoder=self.session.encoder, chunk_minutes=self.session.chunk_minutes,
                                            output_dir=str(self.controller.output_dir),
                                            ram_buffer_bytes=self.session.ram_buffer_bytes), cameras, groups)
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            save_profile(profile, target)
            self.profile_name.setText(f"Profile: {target.name}")
            self._profile_serials = {camera.serial for camera in cameras}
            self._refresh_profiles()
        except (OSError, ValueError, ProfileError) as exc:
            self.profile_name.setText(f"Profile save failed: {exc}")

    def stop_previews(self):
        for tile in self.tiles:
            tile.stop_preview()

    def _pop_out(self, tile):
        if tile.info.serial in self.popouts:
            self.popouts[tile.info.serial].close()
            return
        dialog = CameraPopout(self, tile)
        self.popouts[tile.info.serial] = dialog
        dialog.show()


class CameraPopout(QDialog):
    def __init__(self, view: RecordView, tile: CameraTile):
        super().__init__(view)
        self.view = view
        self.tile = tile
        self.setWindowTitle(f"{tile.info.model} · {tile.info.serial}")
        self.resize(500, 520)
        view.tiles_layout.removeWidget(tile)
        layout = QVBoxLayout(self)
        layout.addWidget(tile)
        tile.set_compact(False)
        tile.popout.setText("Dock camera")

    def closeEvent(self, event):  # noqa: N802 - Qt API
        self.layout().removeWidget(self.tile)
        self.tile.setParent(self.view)
        index = self.view.tiles.index(self.tile)
        self.view.tiles_layout.addWidget(self.tile, index // self.view.tile_columns,
                                         index % self.view.tile_columns)
        self.tile.set_compact(self.view.tile_columns > 1)
        self.tile.popout.setText("Pop out")
        self.view.popouts.pop(self.tile.info.serial, None)
        super().closeEvent(event)
