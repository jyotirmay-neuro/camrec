"""SyncLink device selection and the serial group's physical pin mapping.

Serial URLs require explicit wiring, for example
``serial://COM3?trigger_pin=2&feedback_CAM123=3`` on Windows or
``serial:///dev/ttyACM0?trigger_pin=2&feedback_CAM123=3`` on Linux.
Camera ``trigger_in`` and ``exposure_out`` roles name camera lines, not board pins.
"""

from __future__ import annotations

import csv
import os
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from camrec.errors import CamrecError
from camrec.sync.host import DeviceClockReset, SequenceGap, SerialSyncLink
from camrec.testing.sync_sim import find as find_simulated


def _pin(value: str, board: str) -> int:
    try:
        pin = int(value)
    except ValueError as exc:
        raise CamrecError(f"invalid SyncLink board pin {value!r}") from exc
    if board == "rp2040":
        if pin not in range(10, 16):
            raise CamrecError(f"SyncLink RP2040 input pin GP{pin} must be in GP10..GP15")
    elif not 2 <= pin <= 9:
        raise CamrecError(f"SyncLink AVR signal pin {pin} must be in 2..9 (D10 is F-RAM CS; D11..D13 are SPI)")
    return pin


def find(url: str):
    simulated = find_simulated(url)
    if simulated is not None:
        return simulated
    parsed = urlsplit(url)
    if parsed.scheme != "serial":
        return None
    port = parsed.netloc + parsed.path
    if not port:
        raise CamrecError("serial SyncLink URL needs a port")
    query = parse_qs(parsed.query, strict_parsing=True)
    if any(len(values) != 1 for values in query.values()):
        raise CamrecError("SyncLink pin assignments must be unique")
    allowed = {"trigger_pin", "width_us", "board"}
    unknown = [key for key in query if key not in allowed and not key.startswith("feedback_")]
    if unknown:
        raise CamrecError(f"unknown SyncLink URL parameters: {', '.join(unknown)}")
    if "trigger_pin" not in query:
        raise CamrecError("serial SyncLink URL needs trigger_pin")
    board = query.get("board", ["avr"])[0].lower()
    if board not in ("avr", "rp2040"):
        raise CamrecError(f"unknown SyncLink board {board!r}")
    if board == "rp2040":
        try:
            trigger = int(query["trigger_pin"][0])
        except ValueError as exc:
            raise CamrecError("SyncLink RP2040 trigger output must be GP9") from exc
    else:
        trigger = _pin(query["trigger_pin"][0], board)
    if board == "rp2040" and trigger != 9:
        raise CamrecError("SyncLink RP2040 trigger output must be GP9")
    feedback = {key.removeprefix("feedback_"): _pin(value[0], board) for key, value in query.items()
                if key.startswith("feedback_")}
    if not feedback or "" in feedback or len({trigger, *feedback.values()}) != len(feedback) + 1:
        raise CamrecError("each camera needs a distinct feedback pin, separate from trigger_pin")
    if len(feedback) > 4:
        raise CamrecError("synclink-avr supports at most four feedback inputs")
    if any(len(serial) > 17 or not serial.isascii() or not serial.replace("_", "").isalnum()
           for serial in feedback):
        raise CamrecError("SyncLink feedback names must be 1..17 ASCII letters, digits or underscores")
    try:
        width_us = int(query.get("width_us", ["100"])[0])
    except ValueError as exc:
        raise CamrecError("width_us must be an integer") from exc
    if not 4 <= width_us <= 65_535:
        raise CamrecError("width_us is outside the SyncLink pack limit")
    return SerialGroupDevice(port, trigger, feedback, width_us, board=board)


class SerialGroupDevice:
    """One serial port per group; logs the actual device stream to disk."""

    def __init__(self, port: str, trigger_pin: int, feedback_pins: dict[str, int], width_us: int,
                 link: SerialSyncLink | None = None, board: str = "avr"):
        self.port = port
        self.trigger_pin = trigger_pin
        self.feedback_pins = feedback_pins
        self.width_us = width_us
        self.board = board
        self.link = link
        self.wires: dict[str, tuple[str, str]] = {}
        self.ttl_inputs: dict[str, int] = {}
        self.faults: dict = {}
        self.total_pulses = 0
        self.totals_verified = False
        self._stop_sent = False
        self.events: list[tuple[int, str, str, str]] = []
        self.reset = False
        self.error: Exception | None = None
        self._stop = threading.Event()
        self._reader: threading.Thread | None = None
        self._duration_s = 0.0
        self._rate_hz = 0.0
        self._log_path: Path | None = None

    def wire(self, serial: str, trigger_line: str, exposure_line: str) -> None:
        if serial not in self.feedback_pins:
            raise CamrecError(f"serial SyncLink URL needs feedback_{serial}=<board pin>")
        self.wires[serial] = (trigger_line, exposure_line)

    def add_ttl_input(self, name: str, pin: int) -> None:
        if not name or len(name) > 13 or not name.isascii() or not name.replace("_", "").isalnum():
            raise CamrecError("TTL name must be 1..13 ASCII letters, digits or underscores")
        pin = _pin(str(pin), self.board)
        if pin == self.trigger_pin or pin in self.feedback_pins.values() or pin in self.ttl_inputs.values():
            raise CamrecError(f"TTL pin {pin} is already assigned")
        if len(self.ttl_inputs) >= 2:
            raise CamrecError("SyncLink supports at most two TTL inputs")
        self.ttl_inputs[name] = pin

    def hello(self) -> dict:
        if self.link is None:
            self.link = SerialSyncLink(self.port, timeout=0.25)
        deadline = time.monotonic() + 3.0
        while True:
            try:
                reply = self.link.hello()
                break
            except TimeoutError:
                if time.monotonic() >= deadline:
                    raise
        if len(reply.fields) < 4:
            raise CamrecError("SyncLink HELLO lacks protocol, clock, counter and uid")
        if reply.fields[-1] == "NOFRAM":
            raise CamrecError("SyncLink board has no recognised 16-Mbit F-RAM; outputs remain disabled")
        if self.board == "rp2040" and not reply.fields[-1].startswith("rp2040-"):
            raise CamrecError("SyncLink URL selects RP2040 but the connected board does not identify as RP2040")
        return {"protocol_major": int(reply.fields[0].split(".")[0]),
                "tick_hz": int(reply.fields[1]), "counter_bits": int(reply.fields[2]),
                "uid": reply.fields[-1]}

    def configure(self, rate_hz: float) -> None:
        max_rate = 500 if self.board == "rp2040" else 200
        if not 4 <= rate_hz <= max_rate or self.width_us * rate_hz >= 1_000_000:
            raise CamrecError(f"synclink-{self.board} needs 4..{max_rate} Hz and a pulse width shorter than its period")
        self._rate_hz = rate_hz
        if self.board == "rp2040":
            self.link.configure_output(self.trigger_pin, "trigger", round(rate_hz * 1000),
                                       self.width_us, max_rate_mhz=500_000)
        else:
            self.link.configure_output(self.trigger_pin, "trigger", round(rate_hz * 1000), self.width_us)
        for serial in self.wires:
            self.link.send("CFG", "IN", self.feedback_pins[serial],
                           f"role=feedback_{serial}", "edge=rising")
        for name, pin in self.ttl_inputs.items():
            self.link.send("CFG", "IN", pin, f"role=ttl_{name}", "edge=both")

    def arm(self) -> None:
        self.link.arm()
        self.total_pulses = 0
        self.totals_verified = False
        self._stop_sent = False
        self.reset = False
        self.error = None
        self._stop.clear()

    def attach_log(self, folder: Path) -> None:
        self._log_path = Path(folder) / "sync_events.csv"

    def run(self, rate_hz: float, duration_s: float) -> None:
        if self._log_path is None:
            raise CamrecError("SyncLink log folder is not set")
        self._duration_s = duration_s
        self.link.run()
        self._reader = threading.Thread(target=self._read_loop, name="SyncLink-reader", daemon=True)
        self._reader.start()

    def _reconnect_link(self) -> int:
        """Resume after a USB outage while the AVR keeps its pulse train running."""
        old = self.link
        if not getattr(old, "can_reopen", False):
            raise OSError("SyncLink serial transport cannot be reopened")
        from_seq = old.expected_device_seq
        if from_seq is None:
            raise OSError("SyncLink has no acknowledged sequence to replay")
        try:
            old.close()
        except OSError:
            pass
        deadline = time.monotonic() + 60.0
        last_error: Exception | None = None
        while not self._stop.is_set() and time.monotonic() < deadline:
            candidate = None
            try:
                candidate = SerialSyncLink(self.port, timeout=0.25)
                hello = candidate.hello()
                if "armed=1" not in hello.fields:
                    raise DeviceClockReset("SyncLink board reset or disarmed during serial outage")
                candidate.resume(from_seq)
                self.link = candidate
                return from_seq
            except DeviceClockReset:
                if candidate is not None:
                    candidate.close()
                raise
            except (OSError, TimeoutError) as exc:
                last_error = exc
                if candidate is not None:
                    try:
                        candidate.close()
                    except OSError:
                        pass
                time.sleep(0.25)
        raise OSError(f"SyncLink did not reconnect within 60 s: {last_error}")

    def _read_loop(self) -> None:
        # A sub-50 ms simulated run still needs a chance to read its in-flight
        # lines after the reader thread opens the log file.
        deadline = time.monotonic() + max(self._duration_s, 0.05)
        try:
            with open(self._log_path, "w", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                writer.writerow(("seq", "type", "pulse_index", "t_us"))
                def write_event(msg):
                    if msg.kind == "F" and len(msg.fields) >= 3:
                        writer.writerow((msg.seq, f"{msg.kind}:{msg.fields[0]}",
                                         msg.fields[1], msg.fields[-1]))
                    elif msg.kind == "E" and len(msg.fields) >= 3:
                        writer.writerow((msg.seq, f"E:{msg.fields[0]}:{msg.fields[1]}",
                                         "", msg.fields[-1]))
                    else:
                        writer.writerow((msg.seq, msg.kind,
                                         msg.fields[0] if msg.fields else "",
                                         msg.fields[-1] if msg.fields else ""))
                last_sync = time.monotonic()
                while not self._stop.is_set() and time.monotonic() < deadline:
                    try:
                        msg = self.link.read()
                    except TimeoutError:
                        continue
                    except OSError:
                        seq = self._reconnect_link()
                        writer.writerow((seq, "reconnect_replay", "", ""))
                        continue
                    except SequenceGap as gap:
                        self.link.replay(gap.expected)
                        continue
                    if msg.kind == "P" and msg.fields:
                        self.total_pulses = max(self.total_pulses, int(msg.fields[0]) + 1)
                    elif msg.kind == "PB" and len(msg.fields) >= 2:
                        self.total_pulses = max(self.total_pulses, int(msg.fields[0]) + int(msg.fields[1]))
                    elif msg.kind == "LOST":
                        writer.writerow((msg.seq, "sync_log_gap", msg.fields[0], ""))
                    write_event(msg)
                    if time.monotonic() - last_sync >= 1:
                        fh.flush()
                        os.fsync(fh.fileno())
                        last_sync = time.monotonic()
                fh.flush()
                os.fsync(fh.fileno())
                self.link.stop()
                self._stop_sent = True
                # Bound the drain by the worst configured event load at 1 Mbaud.
                # Short recordings still fail promptly if the board gives no TOTAL.
                cap = 210_000 if self.board == "rp2040" else 84_000
                events = min(cap, self._rate_hz * self._duration_s * (3 + len(self.feedback_pins)))
                drain_s = max(2.0, min(900.0, events * 80 / 100_000 * 1.5))
                totals_deadline = time.monotonic() + drain_s
                while time.monotonic() < totals_deadline:
                    try:
                        msg = self.link.read()
                    except TimeoutError:
                        continue
                    except SequenceGap as gap:
                        self.link.replay(gap.expected)
                        continue
                    if msg.kind == "TOTAL" and len(msg.fields) == 1:
                        total = int(msg.fields[0])
                        if total < self.total_pulses:
                            raise CamrecError("SyncLink TOTAL is below the observed pulse count")
                        self.total_pulses = total
                        self.totals_verified = True
                        writer.writerow((msg.seq, msg.kind, total, ""))
                        fh.flush()
                        os.fsync(fh.fileno())
                        break
                    if msg.kind == "LOST":
                        writer.writerow((msg.seq, "sync_log_gap", msg.fields[0], ""))
                    elif msg.kind == "P" and msg.fields:
                        self.total_pulses = max(self.total_pulses, int(msg.fields[0]) + 1)
                        writer.writerow((msg.seq, msg.kind, msg.fields[0], msg.fields[-1]))
                    elif msg.kind == "PB" and len(msg.fields) >= 2:
                        self.total_pulses = max(self.total_pulses, int(msg.fields[0]) + int(msg.fields[1]))
                        writer.writerow((msg.seq, msg.kind, msg.fields[0], msg.fields[-1]))
                    else:
                        write_event(msg)
                if not self.totals_verified:
                    raise CamrecError("SyncLink STOP returned no exact TOTAL pulse count")
        except DeviceClockReset as exc:
            self.reset = True
            self.error = exc
        except Exception as exc:  # noqa: BLE001 - passed to the group after stopping the camera
            self.error = exc
        finally:
            if not self._stop_sent:
                try:
                    self.link.stop()
                except Exception as exc:  # noqa: BLE001
                    self.error = self.error or exc
            self._stop.set()

    def stop(self) -> None:
        self._stop.set()
        if self._reader is not None and self._reader is not threading.current_thread():
            self._reader.join(timeout=3)
        if self.link is not None:
            self.link.close()

    def wait_stopped(self) -> None:
        if self._reader is not None:
            self._reader.join()
