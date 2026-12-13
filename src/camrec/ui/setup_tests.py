"""Preflight checks for a proposed SyncLink group configuration."""

from __future__ import annotations

from PySide6.QtWidgets import QGroupBox, QLabel, QPushButton, QVBoxLayout


class SetupTestsView(QGroupBox):
    def __init__(self, controller, record_view, parent=None):
        super().__init__("Sync setup checks", parent)
        self.record_view = record_view
        layout = QVBoxLayout(self)
        self.status = QLabel("Select group cameras and line roles before checking the setup.", self)
        self.status.setWordWrap(True)
        for key, label in (
            ("testPulses", "Review trigger pulse setup"),
            ("testTtlInputs", "Review TTL input setup"),
            ("testExposureFeedback", "Review exposure feedback setup"),
            ("testSecondaryFollows", "Review secondary camera setup"),
        ):
            button = QPushButton(label, self)
            button.setObjectName(key)
            button.clicked.connect(lambda _checked=False, k=key: self.check(k))
            layout.addWidget(button)
        layout.addWidget(self.status)

    def check(self, key):
        tiles = [t for t in self.record_view.tiles if t.group_member.isChecked()]
        if not tiles:
            self.status.setText("Select at least one group camera in Record.")
            return
        if any(not t.subject.text().strip() for t in tiles):
            self.status.setText("Every group camera needs a subject ID.")
            return
        if not self.record_view.group_device.text().strip():
            self.status.setText("Enter a SyncLink device URL in Record.")
            return
        role = {"testPulses": "trigger_in", "testTtlInputs": "trigger_in",
                "testExposureFeedback": "exposure_out", "testSecondaryFollows": "trigger_in"}[key]
        missing = [t.info.serial for t in tiles if not t.pending_roles.get(role)]
        if missing:
            self.status.setText(f"Assign {role.replace('_', ' ')} for: {', '.join(missing)}")
            return
        self.status.setText("Configuration is ready for a group run. Physical timing and electrical "
                            "behavior require the hardware validation procedure.")
