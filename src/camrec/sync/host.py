"""Serial transport for SyncLink v1. The group controller owns the recording handshake."""

from __future__ import annotations

import time
from pathlib import Path

from camrec.sync.synclink import FramingError, Message, encode, parse


class SequenceGap(FramingError):
    def __init__(self, expected: int, received: int):
        super().__init__(f"SyncLink sequence gap: expected {expected}, received {received}")
        self.expected = expected
        self.received = received


class DeviceClockReset(FramingError):
    pass


class DeviceFault(FramingError):
    pass


class SerialSyncLink:
    """One port, one ordered command stream; accepts a serial-like port for testing."""

    def __init__(self, port: str | Path, *, baudrate: int = 1_000_000, timeout: float = 2.0, serial_port=None):
        self.port = str(port)
        self.timeout = timeout
        self._serial = serial_port
        self._owns_port = serial_port is None
        self._next_host_seq = 0
        self._next_device_seq: int | None = None
        self._last_device_us: int | None = None
        self._running = False
        self._partial = bytearray()
        if serial_port is None:
            import serial

            link = serial.Serial(port=None, baudrate=baudrate, timeout=timeout, write_timeout=timeout)
            link.dtr = False
            link.rts = False
            link.port = self.port
            link.open()
            self._serial = link

    def close(self) -> None:
        if self._owns_port and self._serial is not None:
            self._serial.close()

    @property
    def expected_device_seq(self) -> int | None:
        return self._next_device_seq

    @property
    def can_reopen(self) -> bool:
        return self._owns_port

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def send(self, kind: str, *fields: object) -> int:
        seq = self._next_host_seq
        wire = encode(seq, kind, *fields)
        count = self._serial.write(wire)
        if count != len(wire):
            raise OSError(f"short SyncLink write: {count} of {len(wire)} bytes")
        self._next_host_seq = (seq + 1) % 2**32
        return seq

    def read(self) -> Message:
        deadline = time.monotonic() + self.timeout
        while b"\n" not in self._partial:
            wire = self._serial.readline()
            if wire:
                self._partial.extend(wire)
                if len(self._partial) > 512:
                    self._partial.clear()
                    raise FramingError("SyncLink line exceeds 512 bytes")
            if b"\n" not in self._partial and (time.monotonic() >= deadline or not wire):
                raise TimeoutError(f"no complete SyncLink line from {self.port} within {self.timeout}s")
        end = self._partial.index(10) + 1
        wire = bytes(self._partial[:end])
        del self._partial[:end]
        msg = parse(wire)
        if msg.kind == "FAULT":
            self._running = False
            raise DeviceFault(f"SyncLink device stopped with fault code {msg.fields[0] if msg.fields else '?'}")
        if self._running and msg.kind == "HELLO":
            self._running = False
            raise DeviceClockReset("SyncLink device reset during RUN")
        if self._next_device_seq is not None and msg.seq != self._next_device_seq:
            raise SequenceGap(self._next_device_seq, msg.seq)
        self._next_device_seq = (msg.seq + 1) % 2**32
        if msg.kind == "LOST":
            if len(msg.fields) != 1:
                raise FramingError("SyncLink LOST needs the first available sequence")
            first_available = int(msg.fields[0])
            if not 0 <= first_available < 2**32 or first_available == msg.seq:
                raise FramingError("SyncLink LOST has an invalid sequence range")
            self._next_device_seq = first_available
        if msg.kind in {"P", "F", "E", "B"}:
            try:
                stamp = int(msg.fields[-1])
            except (IndexError, ValueError) as exc:
                raise FramingError(f"{msg.kind} has no device time") from exc
            if stamp < 0 or stamp >= 2**64:
                raise FramingError("device time is outside uint64")
            if self._last_device_us is not None and stamp < self._last_device_us:
                raise DeviceClockReset("SyncLink device time went backwards")
            self._last_device_us = stamp
        return msg

    def hello(self) -> Message:
        self.send("HELLO")
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            try:
                msg = self.read()
            except SequenceGap:
                # A reopened port may contain the tail of the old live stream.
                # The board pauses that stream when it handles HELLO.
                continue
            if msg.kind == "HELLO":
                if not msg.fields or msg.fields[0].split(".")[0] != "1":
                    raise FramingError("SyncLink protocol major is incompatible with v1")
                return msg
        raise TimeoutError("SyncLink HELLO response was not received")

    def configure_output(self, pin: int, role: str, rate_mhz: int, width_us: int,
                         *, max_rate_mhz: int = 200_000) -> None:
        if not 4_000 <= rate_mhz <= max_rate_mhz or not 4 <= width_us <= 65_535 or width_us * rate_mhz >= 1_000_000_000:
            raise ValueError("pulse rate or width is outside the SyncLink pack limit")
        self.send("CFG", "OUT", pin, f"role={role}", f"rate_mhz={rate_mhz}", f"width_us={width_us}")

    def arm(self) -> None:
        self.send("ARM")
        self._last_device_us = None

    def run(self) -> None:
        self.send("RUN")
        self._running = True

    def stop(self) -> None:
        self.send("STOP")
        self._running = False

    def status(self) -> None:
        self.send("STATUS")

    def replay(self, from_seq: int) -> None:
        self.send("REPLAY", from_seq)
        self._next_device_seq = from_seq
        self._last_device_us = None  # replay may precede the last live timestamp

    def resume(self, from_seq: int) -> None:
        """After a new HELLO, request the retained stream from the last acknowledged line."""
        if hasattr(self._serial, "reset_input_buffer"):
            self._serial.reset_input_buffer()
        self._partial.clear()
        self.status()
        self.replay(from_seq)
        self._running = True
