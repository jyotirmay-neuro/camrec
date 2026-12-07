"""Serial group wiring and device-stream durability, without physical hardware."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from camrec.errors import CamrecError
from camrec.sync.device import SerialGroupDevice, find
from camrec.sync.synclink import Message


class Link:
    def __init__(self):
        self.commands = []
        self.lines = [Message(1, "P", ("0", "0")), Message(2, "P", ("1", "33333"))]

    def hello(self):
        self.commands.append("HELLO")
        return Message(0, "HELLO", ("1.0", "1000000", "64", "board"))

    def configure_output(self, *args):
        self.commands.append(("CFG OUT", args))

    def send(self, *args):
        self.commands.append(("CFG IN", args))

    def arm(self):
        self.commands.append("ARM")

    def run(self):
        self.commands.append("RUN")

    def read(self):
        if self.lines:
            return self.lines.pop(0)
        raise TimeoutError

    def stop(self):
        self.commands.append("STOP")
        self.lines.append(Message(3, "TOTAL", ("2",)))

    def close(self):
        self.commands.append("CLOSE")


@pytest.mark.parametrize("url", ["serial://COM3", "serial://COM3?trigger_pin=2",
                                       "serial://COM3?trigger_pin=2&feedback_CAM=2",
                                       "serial://COM3?trigger_pin=14&feedback_CAM=3"])
def test_serial_group_refuses_missing_or_conflicting_pin_map(url):
    with pytest.raises(CamrecError):
        find(url)


def test_serial_group_logs_received_pulses_and_enforces_explicit_feedback(tmp_path: Path):
    dev = find("serial://COM3?trigger_pin=2&feedback_CAM=3&width_us=50")
    assert isinstance(dev, SerialGroupDevice)
    link = Link()
    dev.link = link
    with pytest.raises(CamrecError, match="feedback_OTHER"):
        dev.wire("OTHER", "Line2", "Line3")
    dev.wire("CAM", "Line2", "Line3")
    assert dev.hello()["protocol_major"] == 1
    dev.configure(30)
    dev.attach_log(tmp_path)
    dev.arm()
    dev.run(30, 0.01)
    dev.wait_stopped()
    dev.stop()
    assert dev.total_pulses == 2
    assert dev.totals_verified
    assert "1,P,0,0" in (tmp_path / "sync_events.csv").read_text()
    assert link.commands[:4] == ["HELLO", ("CFG OUT", (2, "trigger", 30000, 50)),
                                 ("CFG IN", ("CFG", "IN", 3, "role=feedback_CAM", "edge=rising")),
                                 "ARM"]


def test_serial_group_refuses_to_claim_exact_counts_without_device_total(tmp_path: Path):
    class NoTotal(Link):
        def stop(self):
            self.commands.append("STOP")

    dev = SerialGroupDevice("COM3", 2, {"CAM": 3}, 100, link=NoTotal())
    dev.attach_log(tmp_path)
    dev.arm()
    dev.run(30, 0.001)
    dev.wait_stopped()
    assert not dev.totals_verified
    assert "no exact TOTAL" in str(dev.error)
    assert dev.link.commands.count("STOP") == 1


def test_real_group_needs_bench_qualified_first_counter_before_opening_port():
    from camrec.controller.group import Group
    from camrec.errors import RefusedByPreflight

    descriptor = SimpleNamespace(get=lambda _key: None)
    cam = SimpleNamespace(serial="CAM", info=SimpleNamespace(model="model", route="pylon"),
                          match=SimpleNamespace(descriptor=descriptor), descriptor_level=lambda _scope: "L3")
    session = SimpleNamespace(camera=lambda _serial: cam)
    group = Group(session, ["CAM"], sync_device="serial://COM3?trigger_pin=2&feedback_CAM=3")
    with pytest.raises(RefusedByPreflight, match="first_value_after_reset"):
        group.start(duration="00:00:01")
    assert group.device.link is None
