"""A same-vendor group with one SyncLink pulse train and one stop boundary."""

from __future__ import annotations

import csv
import os
from dataclasses import dataclass
from pathlib import Path

from camrec.controller.camera_session import parse_duration
from camrec.errors import CamrecError, RefusedByPreflight
from camrec.testing.sync_sim import find as find_simulated


@dataclass(frozen=True)
class Compatibility:
    serial: str
    model: str
    level_sync: str
    compatible: bool
    reason: str = ""


class Group:
    def __init__(self, session, serials, clock: str = "sync-device", sync_device: str | None = None,
                 rate_hz: float = 30.0):
        if clock != "sync-device":
            raise CamrecError(f"group clock {clock!r} is not supported")
        if not sync_device:
            raise CamrecError("sync-device group needs a device URL")
        self.session = session
        self.serials = tuple(serials)
        if len(set(self.serials)) != len(self.serials) or not self.serials:
            raise CamrecError("a group needs distinct cameras")
        self.cameras = [session.camera(s) for s in self.serials]
        self.clock = clock
        self.url = sync_device
        self.rate_hz = float(rate_hz)
        self.device = find_simulated(sync_device)
        self.started = False

    def compatibility(self) -> list[Compatibility]:
        out = []
        for cam in self.cameras:
            level = cam.descriptor_level("sync")
            synthetic = self.device is not None and cam.info.route in ("fake", "pylon")
            okay = synthetic or level in ("L3", "L4")
            out.append(Compatibility(cam.serial, cam.info.model, level, okay,
                                     "" if okay else "sync scope needs L3 qualification"))
        return out

    def start(self, duration: str = "00:00:05") -> None:
        if self.started:
            raise CamrecError("group is already running")
        if any(not row.compatible for row in self.compatibility()):
            raise RefusedByPreflight("a camera in the group lacks sync qualification")
        if self.device is None:
            raise CamrecError(f"no SyncLink adapter for {self.url!r}")
        hello = self.device.hello()
        if hello["protocol_major"] != 1:
            raise RefusedByPreflight(f"SyncLink protocol major {hello['protocol_major']} is incompatible with v1")
        if not 0 < self.rate_hz <= 200:
            raise RefusedByPreflight("the sync-device rate must be 0–200 Hz")
        d = parse_duration(duration)
        if d is None:
            raise CamrecError("a synced group needs a fixed duration")
        self.device.configure(self.rate_hz)
        started = []
        try:
            # HELLO/CFG and outputs low precede TriggerMode=On on every camera.
            for cam in self.cameras:
                trigger, feedback = self.device.wires[cam.serial]
                cam.configure(duration=d, clock="sync-device", fps=self.rate_hz,
                              roles={"trigger_in": trigger, "exposure_out": feedback})
                cam.start(start_anyway=True)
                started.append(cam)
            # All cameras are grabbing before ARM; no pulse leaves the device before RUN.
            self.device.arm()
            self.device.run(self.rate_hz, d.total_seconds())
            self.started = True
        except BaseException:
            for cam in started:
                cam.stop("error")
            raise

    def wait_finished(self, timeout: float | None = None):
        if not self.started:
            raise CamrecError("group has not started")
        results = [cam.wait_finished(timeout) for cam in self.cameras]
        self.device.stop()
        folder = Path(results[0].path).parent
        self._write_sync_log(folder)
        if self.device.faults.get("reset_at_pulse") is not None:
            self.session.log_event("SYNC_DEVICE_RESET", "sync device reset during the pulse train",
                                   at_pulse=self.device.faults["reset_at_pulse"])
        if self.device.faults.get("drop_lines"):
            self.session.log_event("sync_replayed", "device log lines recovered from its replay buffer",
                                   count=len(self.device.faults["drop_lines"]))
        return results

    def _write_sync_log(self, folder: Path) -> None:
        path = folder / "sync_events.csv"
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(("seq", "type", "pulse_index", "t_us"))
            for n in range(self.device.total_pulses):
                writer.writerow((n, "P", n, round(n * 1e6 / self.rate_hz)))
            fh.flush()
            os.fsync(fh.fileno())
