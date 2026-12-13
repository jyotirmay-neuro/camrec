"""Serial group wiring and device-stream durability, without physical hardware."""

import csv
from pathlib import Path
from types import SimpleNamespace

import pytest

from camrec.controller.group import Group
from camrec.errors import CamrecError
from camrec.sync.device import SerialGroupDevice, find
from camrec.sync.host import DeviceClockReset
from camrec.sync.synclink import Message


class Link:
    def __init__(self):
        self.commands = []
        self.lines = [Message(1, "P", ("0", "0")), Message(2, "P", ("1", "33333"))]

    def hello(self):
        self.commands.append("HELLO")
        return Message(0, "HELLO", ("1.0", "1000000", "64", "board"))

    def configure_output(self, *args, **kwargs):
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


def test_rp2040_serial_pin_map_and_500hz_limit():
    dev = find("serial://COM3?board=rp2040&trigger_pin=9&feedback_CAM=10&width_us=100")
    assert isinstance(dev, SerialGroupDevice)
    assert dev.board == "rp2040"
    dev.link = Link()
    dev.wire("CAM", "Line2", "Line3")
    dev.add_ttl_input("reward", 11)
    dev.configure(500)
    assert dev.link.commands[-1] == ("CFG IN", ("CFG", "IN", 11, "role=ttl_reward", "edge=both"))
    with pytest.raises(CamrecError, match="4..500"):
        dev.configure(501)
    with pytest.raises(CamrecError, match="already assigned"):
        dev.add_ttl_input("duplicate", 10)
    with pytest.raises(CamrecError, match="GP9"):
        find("serial://COM3?board=rp2040&trigger_pin=10&feedback_CAM=11")
    with pytest.raises(CamrecError, match="GP10"):
        find("serial://COM3?board=rp2040&trigger_pin=9&feedback_CAM=9")


def test_serial_closed_loop_uses_feedback_and_camera_counters(tmp_path: Path):
    root = tmp_path / "recording"
    root.mkdir()
    with (root / "chunk_00000_metadata.csv").open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(("pulse_index",))
        for pulse in (0, 1, 3):
            writer.writerow((pulse,))
    with (tmp_path / "sync_events.csv").open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(("seq", "type", "pulse_index", "t_us"))
        writer.writerow((5, "F:CAM", 2, 1000))
    dev = SerialGroupDevice("COM3", 2, {"CAM": 3}, 100)
    dev.total_pulses = 5
    group = Group.__new__(Group)
    group.device = dev
    group.session = SimpleNamespace(folder=tmp_path)
    group.cameras = [SimpleNamespace(serial="CAM")]
    summary = {"frames": {"lost_by_cause": {"transport": 1, "missed_trigger": 1}}}
    result = SimpleNamespace(path=root, summary=summary)
    group._audit_closed_loop([result])
    audit = summary["audits"]["closed_loop"]
    assert audit["missing_pulse_indices"] == [2, 4]
    assert audit["losses"] == {"transport": 1, "exposure_overlap": 1}


def test_serial_log_keeps_feedback_identity_and_ttl_level(tmp_path: Path):
    class Edges(Link):
        def __init__(self):
            super().__init__()
            self.lines = [Message(1, "P", ("0", "100")),
                          Message(2, "F", ("CAM", "0", "110")),
                          Message(3, "E", ("reward", "1", "120"))]

        def stop(self):
            self.commands.append("STOP")
            self.lines.append(Message(4, "TOTAL", ("1",)))

    dev = SerialGroupDevice("COM3", 2, {"CAM": 3}, 100, link=Edges())
    dev.attach_log(tmp_path)
    dev.arm()
    dev.run(30, 0.01)
    dev.wait_stopped()
    rows = list(csv.DictReader((tmp_path / "sync_events.csv").open()))
    assert any(r["type"] == "F:CAM" and r["pulse_index"] == "0" for r in rows)
    assert any(r["type"] == "E:reward:1" and r["t_us"] == "120" for r in rows)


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


def test_serial_group_drains_events_before_exact_total(tmp_path: Path):
    class Backlog(Link):
        def stop(self):
            self.commands.append("STOP")
            self.lines.extend([Message(3, "P", ("2", "66666")), Message(4, "TOTAL", ("3",))])

    dev = SerialGroupDevice("COM3", 2, {"CAM": 3}, 100, link=Backlog())
    dev.attach_log(tmp_path)
    dev.arm()
    dev.run(30, 0.001)
    dev.wait_stopped()
    assert dev.totals_verified and dev.total_pulses == 3
    assert "3,P,2,66666" in (tmp_path / "sync_events.csv").read_text()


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


def test_serial_reconnect_requests_status_and_replays_from_last_ack(monkeypatch):
    class Old:
        can_reopen = True
        expected_device_seq = 42
        closed = False

        def close(self):
            self.closed = True

    class New:
        resumed = None

        def hello(self):
            return Message(50, "HELLO", ("1.0", "1000000", "64", "armed=1", "board"))

        def resume(self, seq):
            self.resumed = seq

    old, new = Old(), New()
    monkeypatch.setattr("camrec.sync.device.SerialSyncLink", lambda *_args, **_kwargs: new)
    dev = SerialGroupDevice("COM3", 2, {"CAM": 3}, 100, link=old)
    assert dev._reconnect_link() == 42
    assert old.closed and dev.link is new and new.resumed == 42


def test_serial_reconnect_refuses_board_that_reset(monkeypatch):
    class Old:
        can_reopen = True
        expected_device_seq = 42

        def close(self):
            pass

    class New:
        def hello(self):
            return Message(0, "HELLO", ("1.0", "1000000", "64", "armed=0", "board"))

        def close(self):
            pass

    monkeypatch.setattr("camrec.sync.device.SerialSyncLink", lambda *_args, **_kwargs: New())
    dev = SerialGroupDevice("COM3", 2, {"CAM": 3}, 100, link=Old())
    with pytest.raises(DeviceClockReset, match="reset or disarmed"):
        dev._reconnect_link()
