"""Live, text-labelled recorder diagnostics."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFormLayout, QLabel, QProgressBar, QVBoxLayout, QWidget

from camrec.core.disk import free_bytes
from camrec.core.util import host_ns


class DiagnosticsView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.setObjectName("diagnosticsView")
        self.controller = controller
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Live recorder diagnostics; unavailable values are shown explicitly."))
        form = QFormLayout()
        self.buffer = QProgressBar(self)
        self.buffer.setObjectName("gauge:bufferFill")
        self.buffer.setRange(0, 100)
        self.buffer.setFormat("%p%")
        form.addRow("Highest RAM buffer fill", self.buffer)
        self.backlog = QLabel(self)
        self.backlog.setObjectName("gauge:encoderBacklog")
        form.addRow("Encoder jobs pending", self.backlog)
        self.disk = QLabel(self)
        self.disk.setObjectName("gauge:diskFree")
        form.addRow("Free space at output", self.disk)
        self.usb = QLabel(self)
        self.usb.setObjectName("gauge:usbErrors")
        form.addRow("USB errors reported", self.usb)
        self.latency = QLabel(self)
        self.latency.setObjectName("gauge:hostLatency")
        form.addRow("Time since latest frame", self.latency)
        layout.addLayout(form)
        layout.addStretch()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.refresh()

    def refresh(self):
        recordings = self.controller.recordings()
        fills = [r.rs.pool.fill_fraction() for r in recordings if r.state == "recording" and r.rs]
        self.buffer.setValue(round(100 * max(fills)) if fills else 0)
        self.buffer.setFormat("%p%" if fills else "No active recording")
        encoder = self.controller.encoder
        self.backlog.setText(str(encoder.pending()) if encoder else "Encoder unavailable")
        try:
            self.disk.setText(f"{free_bytes(self.controller.output_dir, self.controller.env) / 2**30:.1f} GiB")
        except OSError:
            self.disk.setText("Unavailable")
        active = [r for r in recordings if r.state == "recording"]
        errors = sum(r.stats.usb_link_errors + r.stats.usb_phy_errors for r in active)
        self.usb.setText(str(errors) if active else "No active recording")
        ages = [(host_ns() - r.last_frame_mono_ns) / 1e6 for r in active
                if r.last_frame_mono_ns is not None]
        self.latency.setText(f"{max(ages):.0f} ms" if ages else "No frame received")
