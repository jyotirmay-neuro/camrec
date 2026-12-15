"""Set up the SyncLink board for a group by picking a port and pins, instead of typing a device URL."""

from __future__ import annotations

from urllib.parse import parse_qs, urlencode, urlsplit

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from camrec.ui.workers import run_task

BOARDS = (("avr", "SyncLink AVR (Arduino-type board)"), ("rp2040", "SyncLink RP2040 (Raspberry Pi Pico)"))


def list_serial_ports() -> list[tuple[str, str]]:
    """(device, description) for every serial port; empty if pyserial cannot enumerate."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    ports = []
    for port in sorted(list_ports.comports(), key=lambda p: p.device):
        description = port.description if port.description and port.description != "n/a" else ""
        ports.append((port.device, description))
    return ports


def build_url(port: str, board: str, trigger_pin: int, width_us: int, feedback: dict[str, int]) -> str:
    query = {"trigger_pin": trigger_pin}
    if board != "avr":
        query["board"] = board
    if width_us != 100:
        query["width_us"] = width_us
    for serial, pin in feedback.items():
        query[f"feedback_{serial}"] = pin
    prefix = "serial:///" if port.startswith("/") else "serial://"
    return prefix + port.lstrip("/") + "?" + urlencode(query)


def parse_url(url: str) -> dict:
    """Best-effort reading of an existing serial URL to prefill the dialog."""
    parts = urlsplit(url or "")
    if parts.scheme != "serial":
        return {}
    try:
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
    except ValueError:
        return {}
    port = parts.netloc + parts.path
    out = {"port": port, "board": query.get("board", "avr"), "feedback": {}}
    for key, value in query.items():
        if key.startswith("feedback_") and value.isdigit():
            out["feedback"][key.removeprefix("feedback_")] = int(value)
    for key in ("trigger_pin", "width_us"):
        if query.get(key, "").isdigit():
            out[key] = int(query[key])
    return out


class SyncDeviceDialog(QDialog):
    """Port, board, trigger output and one feedback input per group camera → a checked SyncLink URL."""

    def __init__(self, serials: list[str], current_url: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("syncDeviceDialog")
        self.setWindowTitle("Set up the sync device (SyncLink)")
        self.resize(560, 520)
        self.serials = list(serials)
        self._task = None
        prior = parse_url(current_url)
        layout = QVBoxLayout(self)
        help_text = QLabel(
            "Connect the SyncLink board by USB. Wire its trigger output to every group camera's trigger "
            "input line, and each camera's exposure output line to its own SyncLink input pin. Enter the pin "
            "numbers printed on the board below. Camera line names (e.g. Line2) are chosen on the Setup tab.",
            self)
        help_text.setWordWrap(True)
        layout.addWidget(help_text)

        form = QFormLayout()
        port_row = QHBoxLayout()
        self.port = QComboBox(self)
        self.port.setObjectName("syncPort")
        self.port.setEditable(True)
        self.port.setToolTip("The USB serial port of the SyncLink board (COM3, /dev/ttyACM0, ...)")
        refresh = QPushButton("Refresh", self)
        refresh.clicked.connect(lambda: self._fill_ports(self.port.currentData() or self.port.currentText()))
        port_row.addWidget(self.port, 1)
        port_row.addWidget(refresh)
        form.addRow("USB port", port_row)
        self.board = QComboBox(self)
        self.board.setObjectName("syncBoard")
        for key, label in BOARDS:
            self.board.addItem(label, key)
        self.board.setCurrentIndex(max(0, self.board.findData(prior.get("board", "avr"))))
        form.addRow("Board", self.board)
        self.trigger = QSpinBox(self)
        self.trigger.setObjectName("syncTriggerPin")
        form.addRow("Trigger output pin", self.trigger)
        self.width = QSpinBox(self)
        self.width.setObjectName("syncWidth")
        self.width.setRange(4, 65_535)
        self.width.setSuffix(" µs")
        self.width.setValue(prior.get("width_us", 100))
        self.width.setToolTip("Length of each trigger pulse; 100 µs suits most cameras")
        form.addRow("Pulse length", self.width)
        layout.addLayout(form)

        cams = QGroupBox("Exposure feedback input pin for each group camera", self)
        cam_form = QFormLayout(cams)
        self.feedback: dict[str, QSpinBox] = {}
        for index, serial in enumerate(self.serials):
            spin = QSpinBox(cams)
            spin.setObjectName(f"syncFeedback:{serial}")
            self.feedback[serial] = spin
            cam_form.addRow(f"Camera {serial}", spin)
            spin.setProperty("suggest", index)
        if not self.serials:
            cam_form.addRow(QLabel("Tick 'Record in sync group' on at least one camera first."))
        layout.addWidget(cams)

        self.status = QPlainTextEdit(self)
        self.status.setObjectName("syncDialogStatus")
        self.status.setReadOnly(True)
        self.status.setMaximumHeight(110)
        layout.addWidget(self.status)
        self.test_button = QPushButton("Test connection", self)
        self.test_button.setObjectName("syncTestButton")
        self.test_button.clicked.connect(self.test)
        layout.addWidget(self.test_button)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
                                   parent=self)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.board.currentIndexChanged.connect(lambda _i: self._board_changed(prior))
        self._board_changed(prior)
        self._fill_ports(prior.get("port", ""))

    # ------------------------------------------------------------------ fields

    def _fill_ports(self, keep: str = ""):
        self.port.clear()
        for device, description in list_serial_ports():
            self.port.addItem(f"{device} — {description}" if description else device, device)
        if keep and self.port.findData(keep) < 0:
            self.port.addItem(keep, keep)
        if keep:
            self.port.setCurrentIndex(self.port.findData(keep))
        if self.port.count() == 0:
            self.status.setPlainText("No serial port found. Connect the SyncLink board by USB and click Refresh. "
                                     "On Windows it appears as a COM port; on Linux as /dev/ttyACM0 or similar.")

    def _board_changed(self, prior: dict):
        board = self.board.currentData()
        if board == "rp2040":
            self.trigger.setRange(9, 9)
            self.trigger.setValue(9)
            self.trigger.setPrefix("GP")
            low, high, first = 10, 15, 10
        else:
            self.trigger.setRange(2, 9)
            self.trigger.setPrefix("D")
            self.trigger.setValue(prior.get("trigger_pin", 2) if 2 <= prior.get("trigger_pin", 2) <= 9 else 2)
            low, high, first = 2, 9, 3
        for serial, spin in self.feedback.items():
            spin.setRange(low, high)
            spin.setPrefix("GP" if board == "rp2040" else "D")
            wanted = prior.get("feedback", {}).get(serial)
            spin.setValue(wanted if wanted and low <= wanted <= high else min(high, first + spin.property("suggest")))

    def port_name(self) -> str:
        data = self.port.currentData()
        text = self.port.currentText().strip()
        if data and (text == data or text.startswith(f"{data} —")):
            return data
        return text.split(" — ")[0].strip()

    def url(self) -> str:
        return build_url(self.port_name(), self.board.currentData(), self.trigger.value(), self.width.value(),
                         {serial: spin.value() for serial, spin in self.feedback.items()})

    def validate(self) -> str | None:
        """None when the wiring is valid, else what to change."""
        from camrec.errors import CamrecError
        from camrec.sync.device import find

        if not self.serials:
            return "Tick 'Record in sync group' on at least one camera on the Record tab first."
        if not self.port_name():
            return "Choose the USB port of the SyncLink board."
        if self.board.currentData() == "avr" and len(self.serials) > 4:
            return "A SyncLink AVR board has four feedback inputs: use at most four group cameras."
        pins = [spin.value() for spin in self.feedback.values()]
        if len(set(pins)) != len(pins) or self.trigger.value() in pins:
            return "Every camera needs its own feedback pin, different from the trigger output pin."
        try:
            find(self.url())
        except CamrecError as exc:
            return str(exc)
        return None

    def _accept(self):
        problem = self.validate()
        if problem:
            self.status.setPlainText(problem)
            return
        self.accept()

    def test(self):
        from camrec.sync.device import find

        problem = self.validate()
        if problem:
            self.status.setPlainText(problem)
            return
        if self._task is not None:
            return
        url = self.url()
        self.test_button.setEnabled(False)
        self.status.setPlainText(f"Contacting the board on {self.port_name()}...")

        def work(_task):
            device = find(url)
            try:
                return device.hello()
            finally:
                device.stop()

        def done(hello, error):
            self._task = None
            self.test_button.setEnabled(True)
            if error is not None:
                self.status.setPlainText(
                    f"No answer from the board: {error}\n\nCheck that the USB cable is connected, the port is "
                    "correct, no other program (e.g. Arduino IDE serial monitor) has it open, and that the "
                    "board was flashed with the SyncLink firmware ('camrec flash').")
                return
            self.status.setPlainText(f"Connected: SyncLink protocol {hello['protocol_major']}, "
                                     f"board {hello['uid']}, clock {hello['tick_hz']} Hz. Wiring saved when you "
                                     "click OK.")

        self._task = run_task(work, done, name="camrec-sync-test")
