"""'Recordings': finish recordings a crash or power cut left as RAW, discard RAW on request, check results.

RAW chunks live inside each recording folder (in the recording folder chosen on the Record tab, by default
Documents/Camrec), never in a temporary folder, so they survive a crash or restart. camrec deletes a RAW
chunk only after its encoded video was verified frame by frame, or when the user confirms 'Discard RAW'.
"""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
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


def _size(paths) -> int:
    total = 0
    for p in paths:
        try:
            total += p.stat().st_size
        except OSError:
            pass
    return total


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


class RecordingsView(QWidget):
    unfinished_changed = Signal(int)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.setObjectName("recordingsView")
        self.controller = controller
        self.roots: list[Path] = []
        self._task = None
        layout = QVBoxLayout(self)
        intro = QLabel("RAW video waiting to be encoded is kept on disk until camrec has encoded and verified it. "
                       "If camrec or the computer stopped during a recording, finish it here. RAW data is "
                       "deleted only after a verified video exists, or when you choose 'Discard RAW'.", self)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.folder = QLabel(self)
        self.folder.setObjectName("recordingsFolder")
        self.folder.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.folder)
        self.table = QTableWidget(0, 3, self)
        self.table.setObjectName("unfinishedTable")
        self.table.setHorizontalHeaderLabels(["Unfinished recording", "RAW chunks", "RAW size"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.scan_button = QPushButton("Look again", self)
        self.scan_button.setObjectName("scanUnfinishedButton")
        self.recover_all = QPushButton("Finish (recover) all", self)
        self.recover_all.setObjectName("recoverAllButton")
        self.recover_selected = QPushButton("Finish selected", self)
        self.recover_selected.setObjectName("recoverSelectedButton")
        self.discard = QPushButton("Discard RAW of selected...", self)
        self.discard.setObjectName("discardRawButton")
        self.discard.setToolTip("Permanently delete the RAW data of the selected recordings (asks first)")
        self.check_button = QPushButton("Check recordings...", self)
        self.check_button.setObjectName("checkRecordingsButton")
        self.check_button.setToolTip("Verify finished recordings: complete, timing, sync")
        self.open_button = QPushButton("Open folder", self)
        for button in (self.scan_button, self.recover_all, self.recover_selected, self.discard,
                       self.check_button, self.open_button):
            row.addWidget(button)
        layout.addLayout(row)
        self.output = QPlainTextEdit(self)
        self.output.setObjectName("recordingsOutput")
        self.output.setReadOnly(True)
        layout.addWidget(self.output, 1)
        self.scan_button.clicked.connect(self.scan)
        self.recover_all.clicked.connect(lambda: self.recover(self.roots))
        self.recover_selected.clicked.connect(lambda: self.recover(self._selected()))
        self.discard.clicked.connect(self.discard_selected)
        self.check_button.clicked.connect(self.check_folder)
        self.open_button.clicked.connect(self.open_folder)
        self.scan()

    def _selected(self) -> list[Path]:
        rows = sorted({item.row() for item in self.table.selectedItems()})
        return [self.roots[r] for r in rows if r < len(self.roots)]

    def log(self, text: str):
        self.output.appendPlainText(text)

    def busy(self) -> bool:
        return self._task is not None

    def _set_enabled(self):
        idle = self._task is None
        has = bool(self.roots)
        self.scan_button.setEnabled(idle)
        self.recover_all.setEnabled(idle and has)
        self.recover_selected.setEnabled(idle and has)
        self.discard.setEnabled(idle and has)
        self.check_button.setEnabled(idle)

    def scan(self):
        from camrec.controller.recovery import pending_raw, unfinished

        folder = self.controller.output_dir
        self.folder.setText(f"Recording folder: {folder}")
        try:
            self.roots = unfinished(folder)
        except OSError as exc:
            self.roots = []
            self.log(f"Could not read {folder}: {exc}")
        self.table.setRowCount(len(self.roots))
        for index, root in enumerate(self.roots):
            raws = pending_raw(root)
            try:
                name = str(root.relative_to(folder))
            except ValueError:
                name = str(root)
            self.table.setItem(index, 0, QTableWidgetItem(name))
            self.table.setItem(index, 1, QTableWidgetItem(str(len(raws)) if raws else "0 (needs joining)"))
            self.table.setItem(index, 2, QTableWidgetItem(_human(_size(raws))))
        self._set_enabled()
        self.unfinished_changed.emit(len(self.roots))
        return len(self.roots)

    def recover(self, roots):
        from camrec.controller.recovery import recover, unfinished

        roots = list(roots)
        if not roots or self._task is not None:
            if not roots:
                self.log("Select a recording first.")
            return
        if not self.controller.reload_tools():
            from camrec.install_help import ffmpeg_fix

            self.log(ffmpeg_fix().text())
            QMessageBox.warning(self, "FFmpeg is needed", "Recovery needs FFmpeg. Open the 'Check & fix' tab "
                                "and click 'Download FFmpeg' first.")
            return
        encoder = self.controller.encoder

        def work(task):
            # Pass 1 encodes RAW chunks; pass 2 joins them; pass 3 completes the summaries. A pass with
            # nothing left to do only finalizes, so extra passes are harmless.
            for attempt in range(3):
                for root in roots:
                    if attempt == 0:
                        task.say(f"Finishing {root.name}...")
                    recover(root, mixed="keep", encoder=encoder, progress=task.say if attempt == 0 else None)
                while encoder.pending():
                    time.sleep(0.5)
            left = set(unfinished(self.controller.output_dir))
            return [r for r in roots if r in left]

        def done(left, error):
            self._task = None
            if error is not None:
                self.log(f"Recovery stopped: {error}. The RAW data is kept.")
            elif left:
                self.log(f"{len(left)} recording(s) could not be finished; their RAW data is kept. "
                         "See the log folder ('Check & fix' → 'Open log folder') for the reason.")
            else:
                self.log("Done: every selected recording is encoded, verified and joined. "
                         "Its RAW data was removed after verification.")
            self.scan()

        self.log(f"Finishing {len(roots)} recording(s). You can keep using camrec meanwhile.")
        self._task = run_task(work, done, self.log, name="camrec-recover")
        self._set_enabled()

    def discard_selected(self):
        from camrec.controller.recovery import discard_raw, pending_raw

        roots = self._selected()
        if not roots:
            self.log("Select the recordings whose RAW data you want to delete.")
            return
        raws = [raw for root in roots for raw in pending_raw(root)]
        answer = QMessageBox.warning(
            self, "Permanently delete RAW data?",
            f"This permanently deletes {len(raws)} RAW chunk(s) ({_human(_size(raws))}) from "
            f"{len(roots)} recording(s). Video that was not encoded yet is lost and cannot be recovered.\n\n"
            "Encoded and verified video already in those folders is kept.\n\nDelete the RAW data?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        for root in roots:
            try:
                removed = discard_raw(root)
                self.log(f"{root.name}: deleted {len(removed)} RAW chunk(s)")
            except (OSError, RuntimeError) as exc:
                self.log(f"{root.name}: not deleted: {exc}")
        self.scan()

    def check_folder(self):
        from camrec.commands.check import check_recording
        from camrec.controller.recovery import discover

        folder = QFileDialog.getExistingDirectory(self, "Check recordings in folder", str(self.controller.output_dir))
        if not folder:
            return

        def work(task):
            roots = discover(Path(folder))
            out = []
            for root in roots:
                out.append(check_recording(root))
            return out

        def done(results, error):
            self._task = None
            self._set_enabled()
            if error is not None:
                self.log(f"Check failed: {error}")
                return
            if not results:
                self.log(f"No recordings found under {folder}")
                return
            good = 0
            for r in results:
                v = r["verdicts"]
                ok = all(x in ("pass", "not_applicable") for x in v.values())
                good += ok
                self.log(f"{'GOOD   ' if ok else 'CHECK  '} {r['path']}\n        complete: {v['COMPLETE']}, "
                         f"timing: {v['TIMING']}, sync: {v['SYNCED']}")
                for problem in r["problems"]:
                    self.log(f"        - {problem}")
            self.log(f"{good} of {len(results)} recording(s) passed every check.")

        self.log(f"Checking recordings in {folder}...")
        self._task = run_task(work, done, self.log, name="camrec-check-recordings")
        self._set_enabled()

    def open_folder(self):
        folder = self.controller.output_dir
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
