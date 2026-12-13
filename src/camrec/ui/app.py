"""Qt application entry point. Core and CLI imports stay GUI-free."""

from __future__ import annotations

import sys

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMainWindow, QTabWidget, QVBoxLayout, QWidget

from camrec.controller import Controller
from camrec.ui.advanced import AdvancedView
from camrec.ui.decision_queue import DecisionQueueView
from camrec.ui.diagnostics import DiagnosticsView
from camrec.ui.display_view import DisplayView
from camrec.ui.model_library import ModelLibraryWindow
from camrec.ui.record_view import RecordView
from camrec.ui.setup_view import SetupView


class MainWindow(QMainWindow):
    def __init__(self, controller: Controller):
        super().__init__()
        self.controller = controller
        self.model_window = None
        self.setWindowTitle("camrec — camera recorder")
        self.resize(1000, 740)
        body = QWidget(self)
        layout = QVBoxLayout(body)
        self.tabs = QTabWidget(body)
        self.record_view = RecordView(controller)
        self.tabs.addTab(self.record_view, "Record")
        self.setup_view = SetupView(controller, self.record_view)
        self.tabs.addTab(self.setup_view, "Setup")
        self.record_view.profile_loaded.connect(lambda: self.setup_view.refresh_from_profile(self.record_view))
        self.display_view = DisplayView(self.record_view)
        self.tabs.addTab(self.display_view, "Display")
        self.advanced_view = AdvancedView(controller, record_view=self.record_view)
        self.tabs.addTab(self.advanced_view, "Advanced")
        self.diagnostics_view = DiagnosticsView(controller)
        self.tabs.addTab(self.diagnostics_view, "Diagnostics")
        self.tabs.currentChanged.connect(
            lambda index: self.advanced_view.settings_panel.refresh()
            if index == self.tabs.indexOf(self.advanced_view) else None)
        self.record_view.vendor_selector.currentIndexChanged.connect(self._refresh_vendor_views)
        layout.addWidget(self.tabs)
        layout.addWidget(DecisionQueueView(controller))
        self.setCentralWidget(body)
        action = QAction("Camera model library", self)
        action.setObjectName("actionModelLibrary")
        action.triggered.connect(self.open_model_library)
        self.menuBar().addAction(action)

    def _refresh_vendor_views(self, *_args):
        index = self.tabs.indexOf(self.setup_view)
        old = self.setup_view
        self.tabs.removeTab(index)
        old.deleteLater()
        self.setup_view = SetupView(self.controller, self.record_view)
        self.tabs.insertTab(index, self.setup_view, "Setup")
        self.advanced_view.refresh_cameras()

    def open_model_library(self):
        if self.model_window is None:
            self.model_window = ModelLibraryWindow(self.controller, self)
        self.model_window.show()
        self.model_window.raise_()

    def closeEvent(self, event):  # noqa: N802 - Qt API
        self.record_view.stop_previews()
        super().closeEvent(event)


def create_main_window(controller: Controller) -> MainWindow:
    return MainWindow(controller)


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    controller = Controller()
    window = create_main_window(controller)
    window.show()
    try:
        return app.exec()
    finally:
        window.record_view.stop_previews()
        controller.close()
