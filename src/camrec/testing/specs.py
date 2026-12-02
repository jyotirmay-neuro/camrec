"""Plain descriptions of fake cameras, faults and rigs (docs/testing/ACCEPTANCE_CONTRACT.md §2).

These are data only. `fakepylon` (pypylon surface for the v5.4 characterisation) and the fake driver
(Phase 1 Task 3) both build cameras from them.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class FakeCameraSpec:
    serial: str
    vendor: str = "basler"
    model: str = "a2A2048-114umBAS"
    width: int = 64                 # sensor width (pixels) at binning 1
    height: int = 48
    fps: float = 30.0
    pixel_format: str = "Mono8"
    tick_hz: float = 1e9            # camera timestamp ticks per second
    clock_ppm: float = 0.0          # frame-clock error: fps·(1 + ppm·1e-6) frames per true second
    firmware: str = "1.0"
    scan_type: str = "areascan"
    interface: str = "usb3"
    multipart: bool = False         # 3D/ToF multi-part output (excluded camera type)
    seed: int = 0                   # frame content is a pure function of (seed, frame_id)
    t0_ticks: int = 1_000_000_000_000
    nodes: dict[str, Any] | None = None   # node overrides; a value of None removes the node

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class FaultPlan:
    drop_frame_ids: list[int] = field(default_factory=list)   # dropped inside the camera (BlockID continuous)
    disconnect_after_frames: int | None = None
    reconnect_after_s: float | None = None
    missed_triggers: list[int] = field(default_factory=list)
    host_stall_s_at_frame: tuple[int, float] | None = None
    gpu_fail_on_chunk: int | None = None
    crash_after_frames: int | None = None
    ffmpeg_version_change_on_chunk: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RigSpec:
    """The minimum a runner needs from a rig: cameras and their faults. `FakeRig` (Task 3) extends it."""

    cameras: list[FakeCameraSpec]
    faults: dict[str, FaultPlan] = field(default_factory=dict)
    clock: str = "virtual"

    def fault(self, serial: str) -> FaultPlan:
        return self.faults.get(serial) or FaultPlan()

    def to_dict(self) -> dict:
        return {"cameras": [c.to_dict() for c in self.cameras],
                "faults": {k: v.to_dict() for k, v in self.faults.items()},
                "clock": self.clock}

    @classmethod
    def from_dict(cls, data: dict) -> RigSpec:
        return cls(cameras=[FakeCameraSpec(**c) for c in data["cameras"]],
                   faults={k: FaultPlan(**v) for k, v in data.get("faults", {}).items()},
                   clock=data.get("clock", "virtual"))
