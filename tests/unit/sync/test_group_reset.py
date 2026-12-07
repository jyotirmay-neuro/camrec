"""A sync-device reset ends every group member at the lost pulse train."""

from types import SimpleNamespace

from camrec.controller.group import Group
from camrec.testing.sync_sim import SimulatedSyncDevice


class Camera:
    def __init__(self, path, last_pulse_index):
        self.recording = SimpleNamespace(last_pulse_index=last_pulse_index)
        self.path = path
        self.stops = []

    def stop(self, reason):
        self.stops.append(reason)

    def wait_finished(self, _timeout):
        return SimpleNamespace(path=self.path)


class Device:
    faults = {"reset_at_pulse": 20}
    total_pulses = 20

    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


def test_group_reset_stops_all_members_before_collecting_results(tmp_path):
    group = Group.__new__(Group)
    group.started = True
    group.rate_hz = 30.0
    group.device = Device()
    group.cameras = [Camera(tmp_path / f"cam{i}", 19) for i in (1, 2)]
    events = []
    group.session = SimpleNamespace(log_event=lambda *a, **kw: events.append((a, kw)))

    results = group.wait_finished(timeout=1)

    assert len(results) == 2
    assert group.device.stopped
    assert [cam.stops for cam in group.cameras] == [["error"], ["error"]]
    assert events[0][0][0] == "SYNC_DEVICE_RESET"
    assert len((tmp_path / "sync_events.csv").read_text().splitlines()) == 21


def test_simulated_reset_truncates_the_pulse_train():
    commands = []
    rig = SimpleNamespace(inject=lambda *a: commands.append(a),
                          start_external_pulses=lambda *a, **kw: commands.append((a, kw)))
    device = SimulatedSyncDevice(board="avr", rig=rig, faults={"reset_at_pulse": 20})
    device.arm()
    device.run(30.0, 5.0)
    assert device.total_pulses == 20
    assert commands[-1][1]["max_pulses"] == 20
