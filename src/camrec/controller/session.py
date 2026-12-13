"""A recording session: one vendor, one session folder, several independent cameras (plan §5.1).

    <output>/<session>/                     session_group.json, events.jsonl
    <output>/<session>/<subject>_<serial>_<YYYYmmdd_HHMMSS>/   one folder per camera recording

The session folder is created when the first camera starts; `session_group.json` (never `session.json`,
which names one camera recording) lists every recording made in it.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from camrec import __version__
from camrec.controller.camera_session import CameraSession, Recording
from camrec.controller.decisions import Decision, DecisionQueue
from camrec.controller.group import Group
from camrec.core.log import log
from camrec.core.schemas import stamp
from camrec.core.util import atomic_write_json, sanitize_name, unique_dir
from camrec.drivers import base
from camrec.errors import CamrecError, ExcludedCamera, RefusedByPreflight, SubjectRequired, VendorMismatch
from camrec.settings import schema

if TYPE_CHECKING:
    from camrec.controller.controller import Controller


@dataclass(frozen=True)
class AvailableCamera:
    serial: str
    vendor: str
    model: str
    selectable: bool
    reason: str = ""


def excluded_reason(info: base.DeviceInfo) -> str:
    """Permanently excluded camera types (plan §2): '' when the camera can be recorded."""
    if info.scan_type != "areascan":
        return f"{info.scan_type} cameras are not supported (area-scan only)"
    if info.multipart:
        return "3D/ToF multi-part cameras are not supported"
    if info.interface in ("bcon", "mipi", "gmsl", "cameralink"):
        return f"{info.interface} cameras are not supported"
    return ""


class Session:
    def __init__(self, controller: Controller, vendor: str, name: str | None = None, codec: str | None = None,
                 encoder: str | None = None, chunk_minutes: float | None = None, ram_buffer_bytes: int = 0,
                 route: str | None = None):
        self.controller = controller
        self.vendor = vendor.lower()
        expected_route = {"basler": "pylon", "flir": "gentl"}.get(self.vendor)
        if route is not None and route != expected_route and not (self.vendor == "basler" and route == "gentl"):
            raise ValueError(f"{self.vendor} camera route {route!r} is unavailable")
        self.route = route or expected_route
        self.name = sanitize_name(name or f"session_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
        self.codec = codec or schema.get("codec").default
        self.encoder = encoder or schema.get("encoder").default
        self.chunk_minutes = float(chunk_minutes or schema.get("chunk_minutes").default)
        self.ram_buffer_bytes = int(ram_buffer_bytes or 0)
        self.folder: Path | None = None
        self.cameras: dict[str, CameraSession] = {}
        self.groups: list[Group] = []
        self.decisions = DecisionQueue(on_post=self._decision_posted)
        self.capacity: dict[str, Any] = {"overridden": False, "verdicts": []}
        self.closed = False
        self._lock = threading.RLock()
        self._recordings: list[Recording] = []

    def __repr__(self) -> str:
        return f"<Session {self.name} vendor={self.vendor} cameras={list(self.cameras)}>"

    # ------------------------------------------------------------------ cameras

    def _devices(self) -> dict[str, base.DeviceInfo]:
        if self.vendor == "basler" and self.route == "gentl":
            devices = {d.serial: d for d in self.controller.enumerate() if d.vendor != self.vendor}
            devices.update({d.serial: d for d in self.driver().enumerate()})
            return devices
        return {d.serial: d for d in self.controller.enumerate()}

    def driver(self) -> base.CameraDriver:
        return self.controller.driver(self.vendor, self.route)

    def available_cameras(self) -> list[AvailableCamera]:
        out = []
        for info in self._devices().values():
            reason = ""
            if info.vendor != self.vendor:
                reason = (f"vendor {info.vendor}: this session records {self.vendor} cameras only "
                          "(one vendor per session)")
            elif excluded_reason(info):
                reason = excluded_reason(info)
            elif info.serial in self.cameras:
                reason = "already in this session"
            out.append(AvailableCamera(info.serial, info.vendor, info.model, not reason, reason))
        return out

    def add_camera(self, serial: str, subject_id: str) -> CameraSession:
        with self._lock:
            if self.closed:
                raise CamrecError("the session is closed")
            if serial in self.cameras:
                raise CamrecError(f"camera {serial} is already in this session")
            info = self._devices().get(serial)
            if info is None:
                raise CamrecError(f"camera {serial} not found")
            if info.vendor != self.vendor:
                raise VendorMismatch(f"camera {serial} is a {info.vendor} camera; this session records "
                                     f"{self.vendor} cameras only (one vendor per session)")
            why = excluded_reason(info)
            if why:
                raise ExcludedCamera(f"camera {serial} ({info.model}): {why}")
            if not (subject_id or "").strip():
                raise SubjectRequired(f"camera {serial}: a subject ID is required")
            cam = CameraSession(self, info, subject_id)
            self.cameras[serial] = cam
            return cam

    def camera(self, serial: str) -> CameraSession:
        try:
            return self.cameras[serial]
        except KeyError:
            raise CamrecError(f"camera {serial} is not in this session") from None

    def create_group(self, serials, clock: str = "sync-device", **kwargs) -> Group:
        group = Group(self, serials, clock=clock, **kwargs)
        self.groups.append(group)
        return group

    def share_clock(self, serials, *, sync_device: str, rate_hz: float) -> None:
        """Arm one SyncLink clock for independently started camera recordings."""
        from camrec.sync.device import find as find_device

        if getattr(self, "_shared_clock_device", None) is not None:
            raise CamrecError("this session already has a running shared clock")
        serials = tuple(serials)
        if not serials or len(set(serials)) != len(serials):
            raise RefusedByPreflight("shared clock needs distinct cameras")
        device = find_device(sync_device)
        if device is None:
            raise CamrecError(f"no SyncLink adapter for {sync_device!r}")
        max_rate = 500 if getattr(device, "board", "") == "rp2040" else 200
        if not 0 < rate_hz <= max_rate:
            raise RefusedByPreflight(f"shared clock rate must be from 0 to {max_rate} Hz")
        hello = device.hello()
        if hello["protocol_major"] != 1:
            raise RefusedByPreflight("shared clock protocol major is incompatible")
        for serial in serials:
            cam = self.camera(serial)
            if serial not in device.wires:
                raise RefusedByPreflight(f"{serial}: no shared trigger wire declared")
            trigger, feedback = device.wires[serial]
            cam.configure(clock="sync-device", fps=rate_hz,
                          roles={"trigger_in": trigger, "exposure_out": feedback})
        try:
            device.configure(rate_hz)
            if hasattr(device, "attach_log"):
                device.attach_log(self.folder)
            device.arm()
            device.run(rate_hz, 24 * 3600)
        except BaseException:
            device.stop()
            raise
        self._shared_clock_device = device

    # ------------------------------------------------------------------ pre-flight (Task 11)

    def preflight(self):
        """The capacity plan for every idle camera of this session as configured (plan §7.3). Only rules
        (a)-(c) refuse; everything else is a warning the user may accept (`accept_warnings`)."""
        from camrec import capacity
        cams = [c.planned_camera() for c in self.cameras.values() if not c.is_recording]
        if not cams:
            raise CamrecError("no idle camera in this session to plan for")
        machine = capacity.measure_machine(self.controller.output_dir, self.controller.env)
        plan = capacity.plan(cams, self.controller.output_dir, machine=machine)
        self.capacity = {"overridden": False, "verdicts": [v.to_dict() for v in plan.verdicts],
                         "refused": plan.refused}
        for v in plan.verdicts:
            if v.level != "ok":
                log.warning(f"pre-flight {v.resource} [{v.level}{', REFUSED' if v.refuse else ''}]: {v.message}")
        self._write_group_file()
        return plan

    def accept_warnings(self, plan) -> None:
        """Proceed despite the warnings; recorded in session_group.json. Hard refusals cannot be accepted."""
        if getattr(plan, "refused", False):
            raise RefusedByPreflight("the plan has a hard refusal (rules a-c): loss would be certain",
                                     [v for v in plan.verdicts if v.refuse])
        self.capacity = {"overridden": True, "verdicts": [v.to_dict() if hasattr(v, "to_dict") else
                                                          getattr(v, "__dict__", v) for v in plan.verdicts]}
        log.warning(f"pre-flight warnings accepted ({sum(v.level != 'ok' for v in plan.verdicts)} not OK)")
        self._write_group_file()

    # ------------------------------------------------------------------ folder and bookkeeping

    def ensure_folder(self) -> Path:
        with self._lock:
            if self.folder is None:
                self.controller.output_dir.mkdir(parents=True, exist_ok=True)
                self.folder = unique_dir(self.controller.output_dir, self.name)
                self.name = self.folder.name
                self._write_group_file()
                self.log_event("session_opened", f"vendor={self.vendor}")
            return self.folder

    def register_recording(self, rec: Recording) -> None:
        with self._lock:
            self._recordings.append(rec)
            self._write_group_file()
        self.log_event("recording_started", rec.root.name, serial=rec.serial)

    def recording_finished(self, rec: Recording) -> None:
        with self._lock:
            self._write_group_file()
        res = rec.result
        self.log_event("recording_finished", rec.root.name, serial=rec.serial,
                       stop_reason=res.stop_reason if res else None,
                       verified=bool(res and (res.summary.get("joined") or {}).get("verified")))

    def _write_group_file(self) -> None:
        if self.folder is None:
            return
        cams = []
        for rec in self._recordings:
            res = rec.result
            cams.append({"serial": rec.serial, "vendor": rec.info.vendor, "model": rec.info.model,
                         "subject_id": rec.cam.subject_id, "folder": rec.root.name, "state": rec.state,
                         "stop_reason": res.stop_reason if res else None,
                         "rotated_folders": [part.root.name for part in rec.parts]})
        data = {"app_version": __version__, "vendor": self.vendor, "session": self.name,
                "cameras": cams, "groups": [], "capacity": self.capacity}
        atomic_write_json(self.folder / "session_group.json", stamp(data))

    def log_event(self, event: str, body: str = "", **attrs: Any) -> None:
        if self.folder is None:
            return
        rec = {"time_unix_nano": time.time_ns(), "severity_text": "INFO", "body": body or event,
               "attributes": {"event": event, **{k: v for k, v in attrs.items() if v is not None}}}
        with self._lock, open(self.folder / "events.jsonl", "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(rec) + "\n")

    # ------------------------------------------------------------------ decisions

    def post_decision(self, kind: str, text: str, choices=("yes", "no"), default: str | None = None) -> Decision:
        return self.decisions.post(kind, text, choices, default if default is not None else choices[0])

    def _decision_posted(self, d: Decision) -> None:
        self.log_event("decision_posted", d.text, kind=d.kind)

    # ------------------------------------------------------------------ lifetime

    def recordings(self) -> list[Recording]:
        with self._lock:
            return list(self._recordings)

    def owns(self, root: Path) -> bool:
        return any(any(part.root == Path(root) for part in rec.parts) for rec in self.recordings())

    def stop_all(self, reason: str = "user") -> None:
        for cam in self.cameras.values():
            if cam.is_recording:
                cam.stop(reason)

    def close(self, timeout: float | None = 600.0, reason: str = "user") -> None:
        """Stop every running recording and wait until each has finished (joined, or its data kept)."""
        if self.closed:
            return
        self.stop_all(reason)
        for cam in self.cameras.values():
            cancel = getattr(cam, "_schedule_cancel", None)
            if cancel is not None:
                cancel.set()
        deadline = None if timeout is None else time.monotonic() + timeout
        for rec in self.recordings():
            left = None if deadline is None else max(0.0, deadline - time.monotonic())
            rec.done.wait(left)
        shared = getattr(self, "_shared_clock_device", None)
        if shared is not None:
            shared.stop()
            self._shared_clock_device = None
        self.closed = True
