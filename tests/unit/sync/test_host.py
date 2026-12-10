"""Serial framing guards before a real board is connected."""

import pytest

from camrec.sync.host import DeviceClockReset, DeviceFault, SequenceGap, SerialSyncLink
from camrec.sync.synclink import encode, parse


class Port:
    def __init__(self, *lines):
        self.lines = list(lines)
        self.written = []

    def write(self, wire):
        self.written.append(wire)
        return len(wire)

    def readline(self):
        return self.lines.pop(0) if self.lines else b""


def test_serial_hello_and_command_order():
    port = Port(encode(0, "HELLO", "1.0", 1000000, 64, "uid"))
    link = SerialSyncLink("COM1", serial_port=port)
    assert link.hello().fields[0] == "1.0"
    link.configure_output(2, "trigger", 30000, 100)
    link.arm()
    link.run()
    link.stop()
    assert [parse(w).kind for w in port.written] == ["HELLO", "CFG", "ARM", "RUN", "STOP"]


def test_gap_requires_replay_and_clock_cannot_go_backwards():
    port = Port(encode(5, "P", 0, 100), encode(7, "P", 2, 300),
                encode(6, "P", 1, 200), encode(7, "P", 2, 300), encode(8, "P", 3, 1))
    link = SerialSyncLink("COM1", serial_port=port)
    link.read()
    with pytest.raises(SequenceGap) as gap:
        link.read()
    assert gap.value.expected == 6
    link.replay(gap.value.expected)
    assert parse(port.written[-1]).fields == ("6",)
    link.read()
    link.read()
    with pytest.raises(DeviceClockReset, match="backwards"):
        link.read()


def test_second_hello_during_run_is_reset_even_if_sequence_restarts():
    port = Port(encode(10, "P", 0, 0), encode(0, "HELLO", "1.0", 1000000, 64, "uid"))
    link = SerialSyncLink("COM1", serial_port=port)
    link.run()
    link.read()
    with pytest.raises(DeviceClockReset, match="reset"):
        link.read()


def test_partial_serial_read_is_retained_across_timeouts():
    line = encode(0, "P", 0, 10)
    port = Port(line[:5])
    link = SerialSyncLink("COM1", serial_port=port, timeout=0.01)
    with pytest.raises(TimeoutError):
        link.read()
    port.lines.append(line[5:])
    assert link.read().fields == ("0", "10")


def test_unrecoverable_replay_range_is_explicit_and_fault_stops_the_link():
    port = Port(encode(4, "P", 0, 10), encode(5, "LOST", 9),
                encode(9, "P", 4, 20), encode(10, "FAULT", 2))
    link = SerialSyncLink("COM1", serial_port=port)
    assert link.read().seq == 4
    assert link.read().kind == "LOST"
    assert link.read().seq == 9
    with pytest.raises(DeviceFault, match="fault code 2"):
        link.read()


def test_resume_accepts_replayed_timestamps_older_than_last_live_line():
    port = Port(encode(10, "P", 9, 900), encode(7, "P", 6, 600))
    link = SerialSyncLink("COM1", serial_port=port)
    assert link.read().seq == 10
    link.resume(7)
    assert [parse(w).kind for w in port.written] == ["STATUS", "REPLAY"]
    assert link.expected_device_seq == 7
    assert link.read().seq == 7
