"""A same-vendor group with one SyncLink pulse train and one stop boundary."""

from __future__ import annotations

import csv
import os
import time
from dataclasses import dataclass
from pathlib import Path

from camrec.controller.camera_session import parse_duration
from camrec.errors import CamrecError, RefusedByPreflight
from camrec.sync.device import SerialGroupDevice
from camrec.sync.device import find as find_device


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
        self.device = find_device(sync_device)
        self.started = False

    def compatibility(self) -> list[Compatibility]:
        out = []
        for cam in self.cameras:
            level = cam.descriptor_level("sync")
            synthetic = self.device is not None and not isinstance(self.device, SerialGroupDevice) and cam.info.route in ("fake", "pylon")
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
        d = parse_duration(duration)
        if d is None:
            raise CamrecError("a synced group needs a fixed duration")
        if not 0 < self.rate_hz <= 200:
            raise RefusedByPreflight("the sync-device rate must be 0–200 Hz")
        expected_first = {}
        if isinstance(self.device, SerialGroupDevice):
            for cam in self.cameras:
                expected = cam.match.descriptor.get("counters.first_value_after_reset")
                if not isinstance(expected, int) or expected < 0:
                    raise RefusedByPreflight(
                        f"camera {cam.serial}: sync descriptor needs a bench-qualified "
                        "counters.first_value_after_reset")
                expected_first[cam.serial] = expected
        if any(cam.config.rotate_every != "off" for cam in self.cameras):
            raise RefusedByPreflight("rotation of sync-device group members is unavailable")
        started = []
        try:
            hello = self.device.hello()
            if hello["protocol_major"] != 1:
                raise RefusedByPreflight(f"SyncLink protocol major {hello['protocol_major']} is incompatible with v1")
            for cam in self.cameras:
                if cam.serial not in self.device.wires:
                    roles = cam.config.roles
                    if not roles.get("trigger_in") or not roles.get("exposure_out"):
                        raise CamrecError(f"camera {cam.serial}: group needs trigger_in and exposure_out lines")
                    self.device.wire(cam.serial, roles["trigger_in"], roles["exposure_out"])
            self.device.configure(self.rate_hz)
            # HELLO/CFG and outputs low precede TriggerMode=On on every camera.
            for cam in self.cameras:
                trigger, feedback = self.device.wires[cam.serial]
                cam.configure(duration=d, clock="sync-device", fps=self.rate_hz,
                              roles={"trigger_in": trigger, "exposure_out": feedback})
                cam.start(start_anyway=True)
                started.append(cam)
            if isinstance(self.device, SerialGroupDevice):
                self.device.attach_log(self.session.folder)
            # All cameras are grabbing before ARM; no pulse leaves the device before RUN.
            self.device.arm()
            self.device.run(self.rate_hz, d.total_seconds())
            if isinstance(self.device, SerialGroupDevice):
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and any(
                        cam.recording.first_pulse_index is None for cam in self.cameras):
                    if self.device.error:
                        raise CamrecError(f"SyncLink failed before the first frame: {self.device.error}")
                    time.sleep(0.01)
                for cam in self.cameras:
                    first = cam.recording.first_pulse_index
                    expected = expected_first[cam.serial]
                    if first != expected:
                        raise RefusedByPreflight(
                            f"camera {cam.serial}: first trigger counter {first!r}, expected {expected}; "
                            "check CounterReset and wiring")
            self.started = True
        except BaseException:
            for cam in started:
                cam.stop("error")
            if isinstance(self.device, SerialGroupDevice):
                self.device.stop()
            raise

    def wait_finished(self, timeout: float | None = None):
        if not self.started:
            raise CamrecError("group has not started")
        if isinstance(self.device, SerialGroupDevice):
            self.device.wait_stopped()
            for cam in self.cameras:
                if cam.is_recording:
                    cam.stop("error" if self.device.error else "duration")
            results = [cam.wait_finished(timeout) for cam in self.cameras]
            self.device.stop()
            if self.device.error:
                self.session.log_event("SYNC_DEVICE_RESET" if self.device.reset else "sync_log_error",
                                       str(self.device.error))
                raise CamrecError(f"SyncLink stream failed: {self.device.error}")
            return results
        if self.device.faults.get("reset_at_pulse") is not None:
            # A reset drops the trigger outputs. End every member at that shared
            # boundary instead of waiting for each camera's duration backup.
            target = self.device.total_pulses - 1
            deadline = time.monotonic() + min(timeout if timeout is not None else 30.0, 30.0)
            while time.monotonic() < deadline:
                if all(cam.recording is not None and
                       (cam.recording.last_pulse_index or 0) >= target for cam in self.cameras):
                    break
                time.sleep(0.01)
            self.device.stop()
            for cam in self.cameras:
                cam.stop("error")
        results = [cam.wait_finished(timeout) for cam in self.cameras]
        if self.device.faults.get("reset_at_pulse") is None:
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
