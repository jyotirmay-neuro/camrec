"""Nonmodal controller decisions: the recording view stays usable."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class DecisionQueueView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.setObjectName("decisionQueue")
        self.setProperty("count", 0)
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(100)

    def refresh(self):
        pending = self.controller.decisions.pending()
        self.setProperty("count", len(pending))
        while self.layout.count():
            item = self.layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        for decision in pending:
            row = QWidget(self)
            layout = QHBoxLayout(row)
            layout.addWidget(QLabel(decision.text))
            for choice in decision.choices:
                button = QPushButton(choice)
                button.clicked.connect(lambda _checked=False, d=decision, c=choice: d.answer(c, "gui"))
                layout.addWidget(button)
            self.layout.addWidget(row)
