"""Qt application entry point. Core and CLI imports stay GUI-free."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from camrec import __version__, vendors
from camrec.controller import Controller
from camrec.ui.advanced import AdvancedView
from camrec.ui.checks_view import ChecksView
from camrec.ui.decision_queue import DecisionQueueView
from camrec.ui.diagnostics import DiagnosticsView
from camrec.ui.display_view import DisplayView
from camrec.ui.model_library import ModelLibraryWindow
from camrec.ui.record_view import RecordView
from camrec.ui.recordings_view import RecordingsView
from camrec.ui.setup_view import SetupView


class Banner(QFrame):
    """A visible 'camrec is not ready' or 'unfinished recordings' notice with one button that fixes it."""

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.setObjectName(name)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(f"QFrame#{name} {{ background: #5c3b00; border-radius: 4px; }} "
                           f"QFrame#{name} QLabel {{ color: #ffffff; font-weight: bold; }}")
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 4, 8, 4)
        self.text = QLabel(self)
        self.text.setWordWrap(True)
        self.button = QPushButton(self)
        row.addWidget(self.text, 1)
        row.addWidget(self.button)
        self._slot = None
        self.hide()

    def show_notice(self, text: str, button: str, slot):
        self.text.setText(text)
        self.button.setText(button)
        if self._slot is not None:
            self.button.clicked.disconnect(self._slot)
        self._slot = slot
        self.button.clicked.connect(slot)
        self.show()


class MainWindow(QMainWindow):
    def __init__(self, controller: Controller, run_startup_checks: bool = False):
        super().__init__()
        self.controller = controller
        self.model_window = None
        self.finish_timeout_s = 600.0
        self.setWindowTitle(f"camrec {__version__} — camera recorder")
        self.setWindowIcon(app_icon())
        self.resize(1000, 740)
        body = QWidget(self)
        layout = QVBoxLayout(body)
        self.ready_banner = Banner("readyBanner", body)
        self.unfinished_banner = Banner("unfinishedBanner", body)
        layout.addWidget(self.ready_banner)
        layout.addWidget(self.unfinished_banner)
        self.tabs = QTabWidget(body)
        self.record_view = RecordView(controller)
        self.tabs.addTab(self.record_view, "Record")
        self.setup_view = SetupView(controller, self.record_view)
        self.tabs.addTab(self.setup_view, "Setup")
        self.record_view.profile_loaded.connect(lambda: self.setup_view.refresh_from_profile(self.record_view))
        self.display_view = DisplayView(self.record_view)
        self.tabs.addTab(self.display_view, "Display")
        self.recordings_view = RecordingsView(controller)
        self.tabs.addTab(self.recordings_view, "Recordings")
        self.checks_view = ChecksView(controller)
        self.tabs.addTab(self.checks_view, "Check && fix")
        self.advanced_view = AdvancedView(controller, record_view=self.record_view)
        self.tabs.addTab(self.advanced_view, "Advanced")
        self.diagnostics_view = DiagnosticsView(controller)
        self.tabs.addTab(self.diagnostics_view, "Diagnostics")
        self.tabs.currentChanged.connect(self._tab_changed)
        self.record_view.cameras_changed.connect(self._refresh_camera_views)
        self.record_view.output_changed.connect(self.recordings_view.scan)
        self.recordings_view.unfinished_changed.connect(self._show_unfinished)
        self.checks_view.changed.connect(self._software_changed)
        layout.addWidget(self.tabs)
        layout.addWidget(DecisionQueueView(controller))
        self.setCentralWidget(body)
        self._build_menus()
        self._show_unfinished(len(self.recordings_view.roots))
        self._update_ready_banner()
        if run_startup_checks:
            QTimer.singleShot(300, self._startup_checks)

    # ------------------------------------------------------------------ menus

    def _build_menus(self):
        action = QAction("Camera model library", self)
        action.setObjectName("actionModelLibrary")
        action.triggered.connect(self.open_model_library)
        self.menuBar().addAction(action)
        help_menu = self.menuBar().addMenu("Help")
        for name, text, slot in (
            ("actionCheckPc", "Check this computer", lambda: self.show_tab(self.checks_view, run=True)),
            ("actionRecordings", "Unfinished recordings", lambda: self.show_tab(self.recordings_view)),
            ("actionLogs", "Open log folder", self.checks_view.open_logs),
            ("actionSettingsFolder", "Open settings folder", self._open_settings_folder),
            ("actionAbout", "About camrec", self._about),
        ):
            item = QAction(text, self)
            item.setObjectName(name)
            item.triggered.connect(slot)
            help_menu.addAction(item)

    def _open_settings_folder(self):
        from camrec.paths import config_dir

        folder = config_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _about(self):
        from camrec.paths import config_dir, log_dir

        QMessageBox.about(self, "About camrec",
                          f"camrec {__version__}\nBehaviour-video recorder for machine-vision cameras.\n\n"
                          f"Recordings: {self.controller.output_dir}\nSettings: {config_dir()}\nLogs: {log_dir()}\n"
                          f"Python: {sys.executable}")

    def show_tab(self, widget, run: bool = False):
        self.tabs.setCurrentWidget(widget)
        if run and widget is self.checks_view and not self.checks_view.busy():
            self.checks_view.run_checks()

    # ------------------------------------------------------------------ readiness

    def _startup_checks(self):
        self.recordings_view.scan()
        if not self.checks_view.busy():
            self.checks_view.run_checks()

    def _update_ready_banner(self):
        if self.controller.encoder is None:
            self.ready_banner.show_notice(
                "camrec cannot save video yet: FFmpeg (the video encoder) is missing.",
                "Fix it now", lambda: self.show_tab(self.checks_view))
        elif not self.record_view.tiles:
            self.ready_banner.show_notice(
                f"No {vendors.label(self.record_view.session.vendor)} camera found. Connect the camera and click "
                "'Find cameras', or let camrec check what is missing.",
                "Check this computer", lambda: self.show_tab(self.checks_view, run=True))
        else:
            self.ready_banner.hide()

    def _show_unfinished(self, count: int):
        if count:
            self.unfinished_banner.show_notice(
                f"{count} recording(s) from an earlier run were not finished. Their RAW video is safe on disk "
                "until you finish or discard it.", "Finish them",
                lambda: self.show_tab(self.recordings_view))
        else:
            self.unfinished_banner.hide()

    def _software_changed(self):
        self.controller.reload_tools()
        if not self.record_view.any_recording():
            self.record_view.rescan()
        self._update_ready_banner()

    # ------------------------------------------------------------------ views

    def _tab_changed(self, index):
        widget = self.tabs.widget(index)
        if widget is self.advanced_view:
            self.advanced_view.settings_panel.refresh()
        elif widget is self.recordings_view and not self.recordings_view.busy():
            self.recordings_view.scan()

    def _refresh_camera_views(self, *_args):
        if not hasattr(self, "setup_view"):
            return
        index = self.tabs.indexOf(self.setup_view)
        current = self.tabs.currentIndex()
        old = self.setup_view
        self.tabs.removeTab(index)
        old.deleteLater()
        self.setup_view = SetupView(self.controller, self.record_view)
        self.tabs.insertTab(index, self.setup_view, "Setup")
        self.tabs.setCurrentIndex(current)
        self.display_view.refresh_cameras()
        self.advanced_view.refresh_cameras()
        self._update_ready_banner()

    def open_model_library(self):
        if self.model_window is None:
            self.model_window = ModelLibraryWindow(self.controller, self)
        self.model_window.show()
        self.model_window.raise_()

    # ------------------------------------------------------------------ closing

    def _active(self) -> tuple[int, int]:
        recording = sum(1 for rec in self.controller.recordings()
                        if rec.state in ("starting", "recording", "stopping", "encoding"))
        encoder = self.controller.encoder
        return recording, (encoder.pending() if encoder is not None else 0)

    def closeEvent(self, event):  # noqa: N802 - Qt API
        recording, pending = self._active()
        if recording or pending:
            answer = QMessageBox.warning(
                self, "Recordings are still running",
                f"{recording} recording(s) are running or being finished, and {pending} video part(s) are "
                "waiting to be encoded.\n\nClosing stops the recordings now. camrec then finishes the videos "
                "before it exits; if you close before that, the RAW video stays safe on disk and you can finish "
                "it next time on the 'Recordings' tab.\n\nStop recording and close?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.record_view._stop_all()
            for rec in self.controller.recordings():
                if rec.state in ("starting", "recording"):
                    rec.request_stop("user")
            self._wait_for_finish()
        self.record_view.stop_previews()
        super().closeEvent(event)

    def _wait_for_finish(self):
        progress = QProgressDialog("Finishing and verifying the videos...", "Close now (finish later)", 0, 0, self)
        progress.setWindowTitle("camrec is finishing")
        progress.setWindowModality(Qt.WindowModality.ApplicationModal)
        progress.setMinimumDuration(0)
        progress.show()
        deadline = time.monotonic() + self.finish_timeout_s
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if progress.wasCanceled():
                self.finish_timeout_s = 5.0
                break
            recording, pending = self._active()
            if not recording and not pending:
                break
            progress.setLabelText(f"Finishing and verifying the videos... ({recording} recording(s), "
                                  f"{pending} part(s) left)")
            time.sleep(0.05)
        progress.close()


def create_main_window(controller: Controller, run_startup_checks: bool = False) -> MainWindow:
    return MainWindow(controller, run_startup_checks=run_startup_checks)


def app_icon() -> QIcon:
    """The camrec logo shipped in ui/assets."""
    return QIcon(str(Path(__file__).with_name("assets") / "camrec.png"))


def _own_taskbar_identity() -> None:
    """Show the camrec icon in the taskbar/dock, not the Python one.

    Windows groups windows by the process's AppUserModelID; without one of our
    own, camrec is grouped under python.exe and shows Python's icon.
    """
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("camrec.recorder")
        except (AttributeError, OSError):
            pass


def main() -> int:
    from camrec.core.logs import setup_logging
    from camrec.paths import log_dir

    try:
        setup_logging(log_dir(), gui=True)
    except OSError:
        pass
    _own_taskbar_identity()
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("camrec")
    app.setDesktopFileName("camrec")  # Linux: matches camrec.desktop and its icon
    app.setWindowIcon(app_icon())
    controller = Controller()
    window = create_main_window(controller, run_startup_checks=True)
    window.show()
    try:
        return app.exec()
    finally:
        window.record_view.stop_previews()
        controller.close(timeout=window.finish_timeout_s)
