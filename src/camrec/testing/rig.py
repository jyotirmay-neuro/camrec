"""FakeRig: a set of fake cameras plus faults, clocks and machine conditions, described in `rig.json`.

    rig = FakeRig(cameras=[FakeCameraSpec(serial="FAKE0001")], faults={...}, workdir=tmp_path)
    subprocess.run([... "camrec", "record", ...], env={**os.environ, **rig.env})   # CAMREC_FAKE_RIG=<rig.json>
    rig.inject("FAKE0001", "disconnect", for_s=2.0)    # reaches the recorder even in another process
    rig.set_disk_free(1)                                # what camrec.core.disk.free_bytes() will report

The fake driver (`camrec.drivers.fake`) is selected automatically whenever `CAMREC_FAKE_RIG` is set.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from camrec.testing.specs import FakeCameraSpec, FaultPlan

ENV_VAR = "CAMREC_FAKE_RIG"
_INSTANCES: dict[str, FakeRig] = {}


class ControlChannel:
    """Append-only JSON-lines command file. Each reader sees each command once (own read offset)."""

    def __init__(self, path: Path, from_end: bool = False):
        """from_end=True: ignore commands written before this reader existed (devices use this)."""
        self.path = Path(path)
        self._offset = self.path.stat().st_size if (from_end and self.path.exists()) else 0
        self._lock = threading.Lock()

    def append(self, command: dict) -> None:
        line = json.dumps(command, sort_keys=False) + "\n"
        with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())

    def read_new(self) -> list[dict]:
        with self._lock:
            try:
                with open(self.path, encoding="utf-8", newline="\n") as fh:
                    fh.seek(self._offset)
                    data = fh.read()
            except FileNotFoundError:
                return []
            complete = data[:data.rfind("\n") + 1]          # ignore a half-written last line
            self._offset += len(complete.encode("utf-8"))
            return [json.loads(line) for line in complete.splitlines() if line.strip()]


def _plain(value: Any) -> Any:
    if value is None:
        return None
    if is_dataclass(value):
        return asdict(value)
    if hasattr(value, "to_dict"):
        return value.to_dict()
    return value


class FakeRig:
    def __init__(self, cameras: list[FakeCameraSpec], faults: Mapping[str, FaultPlan] | None = None,
                 clock: str = "virtual", disk_free_bytes: int | list[int] | None = None, fake_gpu: bool = False,
                 external_pulses: dict | None = None, machine: Any = None, line_toggles: dict | None = None,
                 sync_faults: dict | None = None,
                 primary_wiring: dict | None = None,
                 virtual_time_s: float = 0.0,
                 wall_clock_iso: str | None = None,
                 workdir: Path | str | None = None,
                 _write: bool = True):
        self.cameras = list(cameras)
        self.faults = dict(faults or {})
        self.clock = clock
        self.disk_free_bytes = disk_free_bytes
        self.fake_gpu = bool(fake_gpu)
        self.external_pulses = external_pulses
        self.line_toggles = line_toggles or {}
        self.sync_faults = sync_faults or {}
        self.primary_wiring = primary_wiring or {}
        self.virtual_time_s = float(virtual_time_s)
        self.wall_clock_iso = wall_clock_iso
        self._time_callbacks: list = []
        self.machine = _plain(machine)
        self._owns_workdir = workdir is None
        self.workdir = Path(workdir) if workdir is not None else Path(tempfile.mkdtemp(prefix="camrec-rig-"))
        self.path = self.workdir / "rig.json"
        self.control = ControlChannel(self.workdir / "control.jsonl")
        self.disk_free_path = self.workdir / "disk_free.json"
        if _write:
            self.workdir.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.to_dict(), indent=1), encoding="utf-8")
            self.control.path.touch()
            if disk_free_bytes is not None:
                self.set_disk_free(disk_free_bytes)
            _INSTANCES[str(self.path.resolve())] = self

    # -- description
    def to_dict(self) -> dict:
        return {"cameras": [c.to_dict() for c in self.cameras],
                "faults": {k: v.to_dict() for k, v in self.faults.items()},
                "clock": self.clock,
                "disk_free_bytes": self.disk_free_bytes,
                "fake_gpu": self.fake_gpu,
                "external_pulses": self.external_pulses,
                "line_toggles": self.line_toggles,
                "sync_faults": self.sync_faults,
                "primary_wiring": self.primary_wiring,
                "virtual_time_s": self.virtual_time_s,
                "wall_clock_iso": self.wall_clock_iso,
                "machine": self.machine}

    def fault(self, serial: str) -> FaultPlan:
        return self.faults.get(serial) or FaultPlan()

    @property
    def env(self) -> dict[str, str]:
        return {ENV_VAR: str(self.path)}

    @classmethod
    def load(cls, path: Path | str) -> FakeRig:
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(cameras=[FakeCameraSpec(**c) for c in data["cameras"]],
                   faults={k: FaultPlan(**v) for k, v in data.get("faults", {}).items()},
                   clock=data.get("clock", "virtual"), disk_free_bytes=data.get("disk_free_bytes"),
                   fake_gpu=data.get("fake_gpu", False), external_pulses=data.get("external_pulses"),
                   machine=data.get("machine"), line_toggles=data.get("line_toggles"),
                   sync_faults=data.get("sync_faults"),
                   primary_wiring=data.get("primary_wiring"),
                   virtual_time_s=data.get("virtual_time_s", 0.0),
                   wall_clock_iso=data.get("wall_clock_iso"),
                   workdir=path.parent, _write=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> FakeRig | None:
        env = os.environ if env is None else env
        p = env.get(ENV_VAR)
        return (_INSTANCES.get(str(Path(p).resolve())) or cls.load(p)) if p else None

    # -- runtime control
    def inject(self, serial: str, kind: str, **params) -> None:
        self.control.append({"serial": serial, "kind": kind, **params})

    def start_external_pulses(self, rate_hz: float, max_pulses: int | None = None,
                              missing: list[int] | None = None) -> None:
        self.external_pulses = {"rate_hz": float(rate_hz), "max_pulses": max_pulses, "missing": missing or [],
                                "faults": self.sync_faults}
        self.inject(None, "external_pulses", rate_hz=float(rate_hz), max_pulses=max_pulses,
                    missing=missing or [], faults=self.sync_faults)

    def schedule_fault(self, serial: str, kind: str, *, at_pulse: int, count: int = 1) -> None:
        if kind not in ("wire_cut", "overtrigger", "usb_drop", "host_stall") or at_pulse < 0 or count < 1:
            raise ValueError("invalid sync fault schedule")
        self.sync_faults.setdefault(serial, []).append({"kind": kind, "at_pulse": at_pulse, "count": count})
        self.path.write_text(json.dumps(self.to_dict(), indent=1), encoding="utf-8")

    def wire_primary(self, serial: str, *, output_line: str, secondaries: dict[str, str]) -> None:
        self.primary_wiring = {"serial": serial, "output_line": output_line, "secondaries": secondaries}
        self.path.write_text(json.dumps(self.to_dict(), indent=1), encoding="utf-8")

    def advance_virtual_time(self, seconds: float) -> None:
        if self.clock != "virtual" or seconds < 0:
            raise ValueError("virtual time can only advance on a virtual rig")
        self.virtual_time_s += float(seconds)
        if self.wall_clock_iso is not None:
            before = datetime.fromisoformat(self.wall_clock_iso)
            after = before + timedelta(seconds=seconds)
            self.wall_clock_iso = after.isoformat()
            for callback in tuple(self._time_callbacks):
                callback(before, after)
        self.path.write_text(json.dumps(self.to_dict(), indent=1), encoding="utf-8")
        self.inject(None, "sync_advance", seconds=self.virtual_time_s)

    def set_wall_clock(self, iso: str) -> None:
        self.wall_clock_iso = datetime.fromisoformat(iso).isoformat()
        self.path.write_text(json.dumps(self.to_dict(), indent=1), encoding="utf-8")

    def on_virtual_time(self, callback) -> None:
        self._time_callbacks.append(callback)

    def schedule_line_toggles(self, serial: str, line: str, at_frames: list[int]) -> None:
        self.line_toggles.setdefault(serial, {})[line] = list(at_frames)
        self.path.write_text(json.dumps(self.to_dict(), indent=1), encoding="utf-8")
        self.inject(serial, "line_toggles", line=line, at_frames=list(at_frames))

    def set_disk_free(self, value: int | list[int]) -> None:
        tmp = self.disk_free_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"bytes": value}), encoding="utf-8")
        os.replace(tmp, self.disk_free_path)

    def cleanup(self) -> None:
        _INSTANCES.pop(str(self.path.resolve()), None)
        if self._owns_workdir:
            shutil.rmtree(self.workdir, ignore_errors=True)
