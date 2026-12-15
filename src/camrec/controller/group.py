"""A same-vendor group with one SyncLink pulse train and one stop boundary."""

from __future__ import annotations

import csv
import os
import time
from dataclasses import dataclass
from pathlib import Path

from camrec.controller.camera_session import parse_duration
from camrec.core.util import atomic_write_json, read_json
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
                 rate_hz: float = 30.0, primary: str | None = None, illum_out: dict | None = None,
                 barcode: dict | None = None):
        if clock not in ("sync-device", "camera-primary"):
            raise CamrecError(f"group clock {clock!r} is not supported")
        if clock == "sync-device" and not sync_device:
            raise CamrecError("sync-device group needs a device URL")
        self.session = session
        self.serials = tuple(serials)
        if len(set(self.serials)) != len(self.serials) or not self.serials:
            raise CamrecError("a group needs distinct cameras")
        self.cameras = [session.camera(s) for s in self.serials]
        self.clock = clock
        self.primary = primary
        self.illum_out = illum_out
        self.barcode = barcode
        if clock == "camera-primary" and primary not in self.serials:
            raise CamrecError("camera-primary group needs a primary member")
        self.url = sync_device
        self.rate_hz = float(rate_hz)
        self.device = find_device(sync_device)
        self.started = False

    def compatibility(self) -> list[Compatibility]:
        out = []
        for cam in self.cameras:
            level = cam.descriptor_level("sync")
            synthetic = (self.clock == "camera-primary" or
                         (self.device is not None and not isinstance(self.device, SerialGroupDevice))) and cam.info.route in ("fake", "pylon")
            okay = synthetic or level in ("L3", "L4")
            out.append(Compatibility(cam.serial, cam.info.model, level, okay,
                                     "" if okay else "sync scope needs L3 qualification"))
        return out

    def start(self, duration: str = "00:00:05") -> None:
        if self.started:
            raise CamrecError("group is already running")
        unqualified = [row for row in self.compatibility() if not row.compatible]
        if unqualified:
            names = ", ".join(f"{row.serial} ({row.model}, sync {row.level_sync})" for row in unqualified)
            raise RefusedByPreflight(f"a camera in the group lacks sync qualification: {names}. A sync group "
                                     "needs cameras qualified at sync level L3 (see HARDWARE_VALIDATION.md); "
                                     "record them independently until then")
        if self.clock == "camera-primary":
            self._start_camera_primary(duration)
            return
        if self.device is None:
            raise CamrecError(f"no SyncLink adapter for {self.url!r}")
        d = parse_duration(duration)
        if d is None:
            raise CamrecError("a synced group needs a fixed duration")
        max_rate = 500 if getattr(self.device, "board", None) == "rp2040" else 200
        if not 0 < self.rate_hz <= max_rate:
            raise RefusedByPreflight(f"the sync-device rate must be 0–{max_rate} Hz")
        if self.illum_out and isinstance(self.device, SerialGroupDevice):
            raise RefusedByPreflight("illumination output needs a qualified SyncLink firmware pack")
        if self.barcode and isinstance(self.device, SerialGroupDevice):
            raise RefusedByPreflight("barcode output needs a qualified SyncLink firmware pack")
        if self.barcode:
            from camrec.sync.barcodes import encoder

            if not isinstance(self.barcode.get("output"), int):
                raise CamrecError("barcode output needs a board pin")
            self.device.barcode_edges = encoder(self.barcode["format"]).edges(d.total_seconds())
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
                if isinstance(self.device, SerialGroupDevice):
                    for name, pin in cam.config.device_ttl_inputs.items():
                        if name not in self.device.ttl_inputs:
                            self.device.add_ttl_input(name, pin)
            self.device.configure(self.rate_hz)
            # HELLO/CFG and outputs low precede TriggerMode=On on every camera.
            for cam in self.cameras:
                trigger, feedback = self.device.wires[cam.serial]
                cam.configure(duration=d, clock="sync-device", fps=self.rate_hz,
                              roles={"trigger_in": trigger, "exposure_out": feedback},
                              illum_pattern=self.illum_out.get("pattern") if self.illum_out else None)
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

    def _start_camera_primary(self, duration: str) -> None:
        from camrec.testing.rig import FakeRig

        d = parse_duration(duration)
        if d is None:
            raise CamrecError("a camera-primary group needs a fixed duration")
        rig = FakeRig.from_env(self.session.controller.env)
        wiring = rig.primary_wiring if rig else {}
        if rig and wiring.get("serial") != self.primary:
            raise CamrecError("fake primary wiring does not match the selected camera")
        primary = self.session.camera(self.primary)
        followers = [cam for cam in self.cameras if cam.serial != self.primary]
        started = []
        try:
            for cam in followers:
                line = wiring.get("secondaries", {}).get(cam.serial) if rig else cam.config.roles.get("trigger_in")
                if not line:
                    raise RefusedByPreflight(f"{cam.serial}: trigger input line is required")
                cam.configure(duration=d, clock="external", roles={"trigger_in": line})
                cam.start(start_anyway=True)
                started.append(cam)
            if rig:
                rig.start_external_pulses(self.rate_hz, max_pulses=round(self.rate_hz * d.total_seconds()))
            output = wiring.get("output_line") if rig else primary.config.roles.get("exposure_out")
            if not output:
                raise RefusedByPreflight("primary exposure output line is required")
            primary.configure(duration=d, clock="free-run", fps=self.rate_hz, roles={"exposure_out": output})
            primary.start(start_anyway=True)
            started.append(primary)
            self.started = True
        except BaseException:
            for cam in started:
                cam.stop("error")
            raise

    def wait_finished(self, timeout: float | None = None):
        if not self.started:
            raise CamrecError("group has not started")
        if getattr(self, "clock", "sync-device") == "camera-primary":
            return [cam.wait_finished(timeout) for cam in self.cameras]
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
            self._audit_closed_loop(results)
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
        self._write_barcode_log(folder)
        self._audit_closed_loop(results)
        if self.device.faults.get("reset_at_pulse") is not None:
            self.session.log_event("SYNC_DEVICE_RESET", "sync device reset during the pulse train",
                                   at_pulse=self.device.faults["reset_at_pulse"])
        if self.device.faults.get("drop_lines"):
            self.session.log_event("sync_replayed", "device log lines recovered from its replay buffer",
                                   count=len(self.device.faults["drop_lines"]))
        return results

    def _write_barcode_log(self, folder: Path) -> None:
        edges = getattr(self.device, "barcode_edges", None)
        if edges is None:
            return
        with open(folder / "barcode_events.csv", "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(("t_s", "level", "format", "pin"))
            for t_s, level in edges:
                writer.writerow((f"{t_s:.9f}", level, self.barcode["format"], self.barcode["output"]))
            fh.flush()
            os.fsync(fh.fileno())

    def _audit_closed_loop(self, results) -> None:
        """Compare sent pulse IDs with each camera's recorded counter IDs."""
        if not hasattr(self.device, "rig") and not isinstance(self.device, SerialGroupDevice):
            return
        causes = {"wire_cut": "wire", "overtrigger": "exposure_overlap",
                  "usb_drop": "transport", "host_stall": "host"}
        feedback: dict[str, set[int]] = {}
        if isinstance(self.device, SerialGroupDevice):
            log = self.session.folder / "sync_events.csv"
            if log.exists():
                with open(log, newline="", encoding="utf-8") as fh:
                    for row in csv.DictReader(fh):
                        kind = row.get("type", "")
                        if kind.startswith("F:") and row.get("pulse_index", "").isdigit():
                            feedback.setdefault(kind[2:], set()).add(int(row["pulse_index"]))
        for cam, result in zip(self.cameras, results, strict=True):
            observed = set()
            metadata_files = list(result.path.glob("chunk_*_metadata.csv"))
            if not metadata_files:
                metadata_files = list(result.path.glob(f"{result.path.name}_metadata.csv"))
            for csv_path in metadata_files:
                with open(csv_path, newline="", encoding="utf-8") as fh:
                    observed.update(int(row["pulse_index"]) for row in csv.DictReader(fh)
                                    if row.get("pulse_index") not in (None, ""))
            missing = set(range(self.device.total_pulses)) - observed
            losses: dict[str, int] = {}
            explained = set()
            if hasattr(self.device, "rig"):
                for fault in self.device.rig.sync_faults.get(cam.serial, ()):
                    affected = set(range(fault["at_pulse"], fault["at_pulse"] + fault["count"])) & missing
                    if affected:
                        cause = causes[fault["kind"]]
                        losses[cause] = losses.get(cause, 0) + len(affected)
                        explained.update(affected)
            else:
                # A feedback edge proves exposure happened. Allocate only as
                # many missing frames as the camera/transport counters support;
                # an absent edge alone cannot distinguish a wire break from a
                # camera rejecting an overlapping trigger.
                exposed = missing & feedback.get(cam.serial, set())
                reported = result.summary.get("frames", {}).get("lost_by_cause", {})
                for cause in ("transport", "host"):
                    count = max(0, int(reported.get(cause, 0)))
                    assigned = sorted(exposed - explained)[:count]
                    if assigned:
                        losses[cause] = len(assigned)
                        explained.update(assigned)
                missed = max(0, int(reported.get("missed_trigger", 0)))
                assigned = sorted(missing - explained - exposed)[:missed]
                if assigned:
                    losses["exposure_overlap"] = len(assigned)
                    explained.update(assigned)
            if missing - explained:
                losses["unclassified"] = len(missing - explained)
            audit = {"pulses_sent": self.device.total_pulses, "frames_observed": len(observed),
                     "losses": losses, "missing_pulse_indices": sorted(missing),
                     "device_total_verified": (
                         self.device.totals_verified if isinstance(self.device, SerialGroupDevice) else True)}
            if isinstance(self.device, SerialGroupDevice):
                audit["feedback_edges"] = len(feedback.get(cam.serial, ()))
                audit["unclassified_reason"] = (
                    "missing feedback does not distinguish wire loss from an unreported camera trigger rejection"
                    if losses.get("unclassified") else None)
            result.summary.setdefault("audits", {})["closed_loop"] = audit
            on_disk = read_json(result.path / "recording_summary.json") or result.summary
            on_disk.setdefault("audits", {})["closed_loop"] = audit
            atomic_write_json(result.path / "recording_summary.json", on_disk)

    def _write_sync_log(self, folder: Path) -> None:
        path = folder / "sync_events.csv"
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(("seq", "type", "pulse_index", "t_us", "kind", "name"))
            for n in range(self.device.total_pulses):
                writer.writerow((n, "P", n, round(n * 1e6 / self.rate_hz), "P", ""))
            seq = self.device.total_pulses
            for cam in self.cameras:
                for name, pin in getattr(getattr(cam, "config", None), "device_ttl_inputs", {}).items():
                    for at_s in getattr(self.device, "input_edges", {}).get(pin, ()):
                        writer.writerow((seq, "E", round(at_s * self.rate_hz), round(at_s * 1e6), "E", name))
                        seq += 1
            fh.flush()
            os.fsync(fh.fileno())
