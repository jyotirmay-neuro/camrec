"""In-process SyncLink device for the hardware-free gate.

The URL registry is deliberately restricted to the simulator. A serial URL is handled by the
SyncLink host adapter, never by this class.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import numpy as np

from camrec.sync import synclink
from camrec.testing.rig import FakeRig

_DEVICES: dict[str, SimulatedSyncDevice] = {}


def simulated_daq_file(device: SimulatedSyncDevice, path: str | Path, *, rate_hz: float,
                       offset_s: float, drift_ppm: float, channels: dict) -> Path:
    """Write sampled edge times from a shared simulated board clock."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not getattr(device, "barcode_edges", None):
        raise ValueError("the simulated device has no barcode output")
    if "barcode" not in channels:
        raise ValueError("DAQ channel map needs barcode")
    rows = [(round((offset_s + t * (1 + drift_ppm * 1e-6)) * rate_hz) / rate_hz,
             "barcode", level) for t, level in device.barcode_edges]
    if path.suffix.lower() == ".csv":
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(("t_s", "channel", "level"))
            writer.writerows(rows)
    elif path.suffix.lower() == ".npy":
        np.save(path, np.array(rows, dtype=[("t_s", "f8"), ("channel", "U32"), ("level", "i1")]))
    else:
        raise ValueError("simulated DAQ supports .csv or .npy")
    return path


def find(url: str) -> SimulatedSyncDevice | None:
    return _DEVICES.get(url)


@dataclass
class SimulatedSyncDevice:
    board: str
    rig: FakeRig
    faults: dict = field(default_factory=dict)
    caps: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.faults = self.faults or {}
        self.url = f"sim://synclink/{uuid4()}"
        _DEVICES[self.url] = self
        self.host_commands: list[synclink.Message] = []
        self.wires: dict[str, tuple[str, str]] = {}
        self.ttl_lines: dict[str, str] = {}
        self.total_pulses = 0
        self.pulses_before_all_cameras_armed = 0
        self.inputs: dict[int, bool] = {}
        self.input_edges: dict[int, list[float]] = {}
        self._armed = False
        self._running = False

    @property
    def protocol_major(self) -> int:
        return int(self.caps.get("protocol_major", 1))

    def command(self, kind: str, *fields: object) -> synclink.Message:
        msg = synclink.parse(synclink.encode(len(self.host_commands), kind, *fields))
        self.host_commands.append(msg)
        return msg

    @property
    def hello_caps(self) -> dict:
        return self.hello()

    def wire(self, serial: str, trigger_line: str, exposure_line: str,
             ttl_line: str | None = None) -> None:
        self.wires[serial] = (trigger_line, exposure_line)
        if ttl_line is not None:
            self.ttl_lines[serial] = ttl_line

    def hello(self) -> dict:
        self.command("HELLO")
        return {"protocol_major": self.protocol_major, "protocol_minor": 0, "board": self.board,
                "tick_hz": 1_000_000, "counter_bits": 64, "uid": self.url,
                "hw_capture_inputs": 4 if self.board == "rp2040" else 0}

    def configure(self, rate_hz: float) -> None:
        self.command("CFG", "OUT", 0, f"rate_mhz={round(rate_hz * 1000)}")
        for serial in self.wires:
            self.command("CFG", "IN", serial, "role=exposure_feedback")

    def arm(self) -> None:
        self.command("ARM")
        self._armed = True
        self.total_pulses = 0
        self.rig.inject(None, "sync_arm")

    def run(self, rate_hz: float, duration_s: float) -> None:
        if not self._armed:
            raise RuntimeError("device was not armed")
        self.command("RUN")
        self._running = True
        planned_pulses = round(rate_hz * duration_s)
        reset_at = self.faults.get("reset_at_pulse")
        self.total_pulses = min(planned_pulses, max(0, int(reset_at))) if reset_at is not None else planned_pulses
        self.rig.start_external_pulses(rate_hz, max_pulses=self.total_pulses,
                                       missing=self.faults.get("missing_pulses"))

    def stop(self) -> None:
        self.command("STOP")
        self._running = False

    def set_input(self, pin: int, level: bool) -> None:
        self.inputs[int(pin)] = bool(level)
        self.rig.inject(None, "sync_input", pin=int(pin), level=bool(level))

    def schedule_input_edges(self, pin: int, *, at_s: list[float]) -> None:
        if any(t < 0 for t in at_s):
            raise ValueError("input edge times must be non-negative")
        self.input_edges[int(pin)] = list(at_s)
