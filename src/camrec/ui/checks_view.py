"""'Check & fix': the self-check, camera doctors and one-click fixes, without a terminal."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from camrec.ui.workers import run_task

LABELS = {
    "python": "Python",
    "ffmpeg": "FFmpeg (video encoder)",
    "basler_driver": "Basler camera support",
    "flir_driver": "Teledyne FLIR camera support",
    "piopsin_driver": "PiOpsin network camera support",
    "cameras": "Connected cameras",
    "ram": "Free memory (RAM)",
    "disk": "Space for recordings",
    "unfinished": "Unfinished recordings",
    "capacity": "Camera capacity",
    "usbfs_memory": "Linux USB memory limit",
}
STATE_TEXT = {"ok": "OK", "warn": "NEEDS ATTENTION", "fail": "PROBLEM"}
STATE_COLOR = {"ok": "#2e7d32", "warn": "#b26a00", "fail": "#c62828"}


class ChecksView(QWidget):
    """Runs `camrec self-check` and `camrec doctor` in the background and offers the fixes as buttons."""

    changed = Signal()             # FFmpeg, a driver or a producer was installed or chosen

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.setObjectName("checksView")
        self.controller = controller
        self.results: list[dict] = []
        self._task = None
        layout = QVBoxLayout(self)
        intro = QLabel("Check this computer before recording. Anything marked NEEDS ATTENTION or PROBLEM "
                       "shows exactly what to do below the list; most fixes are one button.", self)
        intro.setWordWrap(True)
        layout.addWidget(intro)

        top = QHBoxLayout()
        self.run_button = QPushButton("Run all checks", self)
        self.run_button.setObjectName("runChecksButton")
        self.run_button.clicked.connect(self.run_checks)
        top.addWidget(self.run_button)
        self.details_box = QCheckBox("Show technical details", self)
        self.details_box.setObjectName("showTechnicalChecks")
        self.details_box.toggled.connect(self._fill)
        top.addWidget(self.details_box)
        top.addStretch()
        self.summary = QLabel("Not checked yet", self)
        self.summary.setObjectName("checksSummary")
        top.addWidget(self.summary)
        layout.addLayout(top)

        self.table = QTableWidget(0, 3, self)
        self.table.setObjectName("checksTable")
        self.table.setHorizontalHeaderLabels(["Status", "Check", "Result"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._show_fix)
        layout.addWidget(self.table, 2)

        self.fix = QPlainTextEdit(self)
        self.fix.setObjectName("checkFix")
        self.fix.setReadOnly(True)
        self.fix.setMaximumHeight(110)
        self.fix.setPlaceholderText("Select a check to see how to fix it.")
        layout.addWidget(self.fix)

        actions = QGroupBox("Fix it", self)
        grid = QGridLayout(actions)
        self.buttons: dict[str, QPushButton] = {}

        def add(key, text, slot, row, col, tip=""):
            button = QPushButton(text, actions)
            button.setObjectName(f"fix:{key}")
            button.setToolTip(tip)
            button.clicked.connect(slot)
            grid.addWidget(button, row, col)
            self.buttons[key] = button

        grid.addWidget(QLabel("FFmpeg"), 0, 0)
        add("downloadFfmpeg", "Download FFmpeg", self.download_ffmpeg, 0, 1,
            "Downloads FFmpeg from PyPI into camrec's own data folder")
        add("chooseFfmpeg", "Choose FFmpeg...", self.choose_ffmpeg, 0, 2, "Use an ffmpeg executable already on this PC")
        add("doctorFfmpeg", "Test FFmpeg", lambda: self.run_doctor("ffmpeg"), 0, 3)
        grid.addWidget(QLabel("Basler"), 1, 0)
        add("installBasler", "Install Basler support", self.install_basler, 1, 1,
            "Installs Basler's pypylon package into this camrec")
        add("doctorBasler", "Check Basler cameras", lambda: self.run_doctor("basler"), 1, 2)
        grid.addWidget(QLabel("Teledyne FLIR"), 2, 0)
        add("installFlir", "Install FLIR support", self.install_flir, 2, 1,
            "Installs the Python GenTL bridge (harvesters); the Spinnaker SDK comes from Teledyne FLIR")
        add("chooseCti", "Choose FLIR GenTL producer...", self.choose_cti, 2, 2,
            "Pick the Spinnaker_GenTL.cti file installed with the Spinnaker SDK")
        add("doctorFlir", "Check FLIR cameras", lambda: self.run_doctor("flir"), 2, 3)
        grid.addWidget(QLabel("PiOpsin"), 3, 0)
        add("installPiopsin", "Install PiOpsin support", self.install_piopsin, 3, 1,
            "Installs the client for PiOpsin network cameras (a Raspberry Pi with a camera module)")
        add("piopsinHosts", "Camera addresses...", self.edit_piopsin_hosts, 3, 2,
            "Only for cameras that are not found by themselves, for example behind a router")
        add("doctorPiopsin", "Check PiOpsin cameras", lambda: self.run_doctor("piopsin"), 3, 3)
        row = 4
        if sys.platform.startswith("linux"):
            grid.addWidget(QLabel("Linux"), row, 0)
            add("doctorLinux", "Show camera permission steps", lambda: self.run_doctor("linux"), row, 1)
            row += 1
        grid.addWidget(QLabel("Help"), row, 0)
        add("openLogs", "Open log folder", self.open_logs, row, 1)
        add("copyOutput", "Copy report", self.copy_output, row, 2,
            "Copy the check results and output below, e.g. to send to your lab's support person")
        for column in (1, 2, 3):
            grid.setColumnStretch(column, 1)
        layout.addWidget(actions)

        self.output = QPlainTextEdit(self)
        self.output.setObjectName("checksOutput")
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("Output of checks and fixes appears here.")
        layout.addWidget(self.output, 1)

    # ------------------------------------------------------------------ helpers

    def busy(self) -> bool:
        return self._task is not None

    def _set_busy(self, text: str | None):
        enabled = text is None
        self.run_button.setEnabled(enabled)
        for button in self.buttons.values():
            if button.objectName() not in ("fix:openLogs", "fix:copyOutput"):
                button.setEnabled(enabled)
        if text:
            self.summary.setText(text)
            QGuiApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)
        else:
            QGuiApplication.restoreOverrideCursor()

    def log(self, text: str):
        self.output.appendPlainText(text)

    def _start(self, label: str, fn, done):
        if self._task is not None:
            return False
        self._set_busy(label)
        self.log(f"--- {label}")

        def finished(result, error):
            self._task = None
            self._set_busy(None)
            done(result, error)

        self._task = run_task(fn, finished, self.log, name="camrec-check")
        return True

    # ------------------------------------------------------------------ self-check

    def run_checks(self):
        from camrec.commands.self_check import collect

        output_dir = self.controller.output_dir

        def done(result, error):
            if error is not None:
                self.summary.setText("Checks could not run")
                self.log(f"Checks failed: {error}")
                return
            self.results = result["checks"]
            self._fill()
            problems = [c for c in self.results if c.get("essential") and c["state"] != "ok"]
            fails = [c for c in problems if c["state"] == "fail"]
            if fails:
                self.summary.setText(f"{len(fails)} problem(s) must be fixed before recording")
            elif problems:
                self.summary.setText(f"Ready; {len(problems)} item(s) need attention")
            else:
                self.summary.setText("All essential checks passed")
            self.log(self.summary.text())

        env = dict(self.controller.env)
        self._start("Checking this computer...", lambda _task: collect(output_dir=output_dir, env=env), done)

    def essential_problems(self) -> list[dict]:
        return [c for c in self.results if c.get("essential") and c["state"] == "fail"]

    def _fill(self, *_args):
        rows = [c for c in self.results if self.details_box.isChecked() or c.get("essential")]
        rows.sort(key=lambda c: ({"fail": 0, "warn": 1, "ok": 2}.get(c["state"], 3)))
        self.table.setRowCount(len(rows))
        for index, check in enumerate(rows):
            status = QTableWidgetItem(STATE_TEXT.get(check["state"], check["state"].upper()))
            status.setForeground(QColor(STATE_COLOR.get(check["state"], "#000000")))
            font = status.font()
            font.setBold(True)
            status.setFont(font)
            status.setData(Qt.ItemDataRole.UserRole, check)
            self.table.setItem(index, 0, status)
            self.table.setItem(index, 1, QTableWidgetItem(LABELS.get(check["name"],
                                                                     check["name"].replace("_", " "))))
            self.table.setItem(index, 2, QTableWidgetItem(check["detail"]))
        self.table.setColumnWidth(0, max(150, self.table.fontMetrics().horizontalAdvance("NEEDS ATTENTION") + 40))
        self.table.setColumnWidth(1, max(220, self.table.fontMetrics().horizontalAdvance(
            "Teledyne FLIR camera support") + 30))
        first_problem = next((i for i, c in enumerate(rows) if c["state"] != "ok"), None)
        if first_problem is not None:
            self.table.selectRow(first_problem)
        else:
            self.fix.setPlainText("Everything essential is ready." if rows else "")

    def _show_fix(self):
        items = self.table.selectedItems()
        if not items:
            return
        check = self.table.item(items[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        if check["state"] == "ok":
            self.fix.setPlainText(f"{LABELS.get(check['name'], check['name'])}: nothing to fix.")
        else:
            self.fix.setPlainText(check.get("fix") or check["detail"])

    # ------------------------------------------------------------------ doctors

    def run_doctor(self, target: str):
        from camrec.commands.doctor import diagnose

        def done(result, error):
            if error is not None:
                self.log(f"Check failed: {error}")
            else:
                self.log("Result: OK" if result == 0 else "Result: needs attention (see the steps above)")

        self._start(f"Checking {target}...", lambda task: diagnose(target, task.say), done)

    # ------------------------------------------------------------------ fixes

    def download_ffmpeg(self):
        from camrec.tools.first_run import configure_ffmpeg, download_ffmpeg

        answer = QMessageBox.question(
            self, "Download FFmpeg?",
            "camrec will download FFmpeg (up to about 100 MB, from the Python Package Index) and keep it in "
            "camrec's own data folder. An internet connection is needed. Continue?")
        if answer != QMessageBox.StandardButton.Yes:
            return

        def work(task):
            task.say("Downloading FFmpeg; this can take a few minutes...")
            path = download_ffmpeg()
            configure_ffmpeg(path)
            return path

        def done(path, error):
            if error is not None:
                self.log(f"FFmpeg download failed: {error}\nCheck the internet connection and try again, or "
                         "install FFmpeg yourself and use 'Choose FFmpeg...'.")
                return
            self.log(f"FFmpeg installed: {path}")
            self._ffmpeg_ready()

        self._start("Downloading FFmpeg...", work, done)

    def choose_ffmpeg(self):
        from camrec.tools.first_run import configure_ffmpeg

        pattern = "FFmpeg (ffmpeg.exe)" if sys.platform == "win32" else "FFmpeg (ffmpeg*)"
        path, _filter = QFileDialog.getOpenFileName(self, "Choose the ffmpeg executable", str(Path.home()),
                                                    f"{pattern};;All files (*)")
        if not path:
            return
        try:
            configure_ffmpeg(Path(path))
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.log(f"That file cannot be used: {exc}")
            QMessageBox.warning(self, "Not a working FFmpeg", str(exc))
            return
        self.log(f"Using FFmpeg at {path}")
        self._ffmpeg_ready()

    def _ffmpeg_ready(self):
        if self.controller.reload_tools():
            self.log("FFmpeg is ready; recordings can be encoded now.")
        self.changed.emit()
        self.run_checks_later()

    def _install(self, label, packages, after: str):
        from camrec.install_help import install_packages, needs_admin, pip_install_command

        command = pip_install_command(packages)
        if needs_admin():
            self.log(f"{label} must be installed by an administrator. Open a terminal and run:\n  {command}")
            QMessageBox.information(self, f"Install {label}",
                                    f"Open a terminal and run this command (it asks for your password):\n\n"
                                    f"{command}\n\nThen restart camrec.")
            return
        answer = QMessageBox.question(
            self, f"Install {label}?",
            f"camrec will run:\n\n{command}\n\nAn internet connection is needed. Continue?")
        if answer != QMessageBox.StandardButton.Yes:
            return

        def work(task):
            task.say(f"Running: {command}")
            return install_packages(packages)

        def done(result, error):
            if error is not None:
                self.log(f"Install failed: {error}")
                return
            ok, tail = result
            self.log(tail)
            if not ok:
                self.log(f"{label} was NOT installed. Read the lines above; you can also run the command "
                         f"yourself in a terminal:\n  {command}")
                return
            self.log(f"{label} installed. {after}")
            self.controller.reset_drivers()
            self.changed.emit()
            QMessageBox.information(self, f"{label} installed", f"{label} is installed. {after}")

        self._start(f"Installing {label}...", work, done)

    def install_basler(self):
        from camrec.install_help import BASLER_PACKAGES

        self._install("Basler support (pypylon)", BASLER_PACKAGES,
                      "Close and reopen camrec, connect the camera, then click 'Find cameras' on the Record tab.")

    def install_flir(self):
        from camrec.install_help import FLIR_PACKAGES

        self._install("FLIR support (harvesters)", FLIR_PACKAGES,
                      "Install Teledyne FLIR's Spinnaker SDK if you have not, choose its GenTL producer here, "
                      "then close and reopen camrec.")

    def install_piopsin(self):
        from camrec.install_help import PIOPSIN_PACKAGES

        self._install("PiOpsin support", PIOPSIN_PACKAGES,
                      "Close and reopen camrec, switch the camera on, then click 'Find cameras' on the Record tab.")

    def edit_piopsin_hosts(self):
        from camrec.settings import store

        settings = store.load()
        text, ok = QInputDialog.getText(
            self, "PiOpsin camera addresses", "Addresses of cameras that are not found by themselves, separated by "
            "commas (for example 192.168.1.42):", text=str(settings.get("piopsin_hosts") or ""))
        if not ok:
            return
        settings.set("piopsin_hosts", text.strip())
        store.save(settings)
        self.controller.reset_drivers()
        self.changed.emit()
        self.run_doctor("piopsin")

    def choose_cti(self):
        from camrec.install_help import save_gentl_cti

        start = "C:/Program Files/Teledyne/Spinnaker" if sys.platform == "win32" else "/opt/spinnaker"
        path, _filter = QFileDialog.getOpenFileName(self, "Choose the FLIR GenTL producer (.cti)", start,
                                                    "GenTL producer (*.cti)")
        if not path:
            return
        try:
            save_gentl_cti(Path(path))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Not a GenTL producer", str(exc))
            return
        self.log(f"FLIR GenTL producer set to {path}; camrec will use it from now on.")
        self.controller.reset_drivers()
        self.changed.emit()
        self.run_doctor("flir")

    def open_logs(self):
        from camrec.paths import log_dir

        folder = log_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def copy_output(self):
        lines = [f"[{STATE_TEXT.get(c['state'], c['state'])}] {LABELS.get(c['name'], c['name'])}: {c['detail']}"
                 for c in self.results]
        QGuiApplication.clipboard().setText("\n".join(lines) + "\n\n" + self.output.toPlainText())
        self.summary.setText("Report copied to the clipboard")

    def run_checks_later(self):
        if self._task is None:
            self.run_checks()
