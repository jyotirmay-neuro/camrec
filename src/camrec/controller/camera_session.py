"""One camera in a session (`CameraSession`, the contract's CameraHandle) and one recording of it (`Recording`).

The acquisition side is v5.4's CameraWorker (camrec.testing.legacy.v54) moved behind the driver contract
(camrec.drivers.base): every guarantee is kept as it was —

- RAW first: every frame is copied into the RAM pool and handed to the RAW writer (camrec.core.raw_writer);
  when the pool is full the frame waits in the driver's buffers, never dropped by the host;
- every missing frame is counted from the camera's own FrameID (BlockID says where it was lost), with the
  camera timestamp as fallback; grab failures are counted separately and never twice;
- a camera that disappears starts a new segment after reconnecting; the outage is counted as lost frames;
- encoder settings are fixed for the whole recording so the chunks join by stream copy.

New in camrec (plan §7.4, §7.7):

- a fixed duration stops on the exact frame, by the camera's clock: the last frame recorded is the first whose
  camera time reaches start + duration (with a host-clock backup while the camera is lost);
- a free run stops cleanly when free space reaches the disk reserve (`disk_reserve`, not a loss);
- `.recording_active` is held under an OS lock for the whole recording, and the camera itself under a
  per-camera lock, so neither recovery nor a second camrec can touch a live recording or steal its camera.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from camrec import __version__
from camrec.controller import descriptor as descriptors
from camrec.controller.results import RecordingResult, empty_losses, finalize_summary
from camrec.core import config as C
from camrec.core.disk import free_bytes
from camrec.core.encoders import choose_encoder, encoder_args, encoder_label
from camrec.core.frames import _END, AcqStats, EventItem, FramePacket, SegmentBreak
from camrec.core.log import LOG_DATEFMT, LOG_FORMAT, RL, log
from camrec.core.pixels import spec as pixel_spec
from camrec.core.pool import FramePool
from camrec.core.ram_budget import ram_budget
from camrec.core.raw_writer import RawChunkWriter, RecordingSession
from camrec.core.schemas import stamp
from camrec.core.speed import saved_speed_table
from camrec.core.util import atomic_write_json, host_ns, mib, read_json, sanitize_name, unique_dir, utc_iso_ns
from camrec.drivers import base
from camrec.errors import CameraInUse, CamrecError, ProfileError, RefusedByPreflight, SubjectRequired
from camrec.io_roles import validate as validate_io_roles
from camrec.platform import acquire_instance_lock, hold_keep_awake
from camrec.platform.compat import (
    THREAD_PRIORITY_HIGHEST,
    available_ram_bytes,
    win_set_thread_priority,
)
from camrec.settings import schema

if TYPE_CHECKING:
    from camrec.controller.session import Session

POOL_MAX_SECONDS = 120.0        # the RAM pool never holds more than this much video (tiny frames, high fps)
CAMERA_SETTINGS = ("exposure_us", "gain_db", "fps", "binning", "binning_mode", "roi", "stream_format",
                   "stream_quality", "ttl_start", "pre_trigger_s")
DRAIN_REASONS = ("user", "ttl", "schedule", "duration_reached")     # stops that keep what a buffered camera still holds
ENCODER_CHOICES = ("auto", "cpu", "gpu", "fakegpu")
_KEEP = object()


def parse_duration(value: Any) -> timedelta | None:
    """None/'free' -> free run; 'HH:MM:SS', a timedelta or seconds -> fixed (1 s .. 24 h, else ProfileError)."""
    if value is None:
        return None
    if isinstance(value, timedelta):
        value = schema.format_duration(value) if value.total_seconds() == int(value.total_seconds()) else value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = schema.format_duration(timedelta(seconds=int(value)))
    if not isinstance(value, str):
        raise ProfileError(f"duration: expected 'free', 'HH:MM:SS' or seconds, got {value!r}")
    return schema.parse_duration(value)


@dataclass
class RecordingConfig:
    duration: timedelta | None = field(default_factory=lambda: schema.parse_duration(schema.get("duration").default))
    clock: str = "free-run"
    codec: str = C.DEFAULT_CODEC
    encoder: str = C.DEFAULT_ENCODER_CHOICE
    chunk_minutes: float = C.DEFAULT_CHUNK_MINUTES
    rotate_every: str = "off"
    pixel_format: str = "Mono8"
    ram_buffer_bytes: int = 0
    roles: dict[str, str] = field(default_factory=dict)
    start_stop_in: dict[str, Any] | None = None
    device_ttl_inputs: dict[str, int] = field(default_factory=dict)
    illum_pattern: str = ""
    schedule: dict[str, str] | None = None
    settings: dict[str, Any] = field(default_factory=dict)      # camera-scope overrides


def check_roles(controller, info: base.DeviceInfo, match, roles: dict) -> None:
    """Raise ProfileError when `roles` (camera line → role) are not allowed for this camera and its
    qualification. The GUI calls this as soon as a line is chosen, so the refusal is never a surprise."""
    # The tiny built-in fake a2A is a synthetic wiring fixture. Full-size fake cameras and user
    # descriptors still have to pass the ordinary L3/electrical gate, so tests cannot mask it.
    from camrec.testing.rig import FakeRig

    rig = FakeRig.from_env(controller.env)
    spec = next((s for s in rig.cameras if s.serial == info.serial), None) if rig else None
    synthetic = bool(spec and spec.model in {"a2A2048-114umBAS", "a2A1920-160umBAS"}
                     and spec.width * spec.height <= 8192
                     and match.descriptor.source == "builtin"
                     and match.kind != "provisional")
    descriptor = match.descriptor
    if synthetic and not descriptor.get("io.lines"):
        from camrec.models import load
        descriptor = load("basler/a2A2048-114umBAS")
    validate_io_roles(roles, descriptor, match.level("sync"), synthetic=synthetic)


def _network_needs(handle, stream_format: str | None) -> dict[str, Any] | None:
    """What the capacity planner must know about a camera that sends over a network; None for all others."""
    measure = getattr(handle, "link_bytes_s", None)
    if measure is None:
        return None
    return {"stream_format": stream_format or schema.get("stream_format").default, "link_bytes_s": measure()}


class CameraSession:
    """A camera added to a session: configure, then start/stop recordings of it."""

    def __init__(self, session: Session, info: base.DeviceInfo, subject_id: str):
        if not (subject_id or "").strip():
            raise SubjectRequired(f"camera {info.serial}: a subject ID is required")
        self.session = session
        self.info = info
        self.serial = info.serial
        self.subject_id = subject_id.strip()
        self.config = RecordingConfig(codec=session.codec, encoder=session.encoder,
                                      chunk_minutes=session.chunk_minutes,
                                      ram_buffer_bytes=session.ram_buffer_bytes)
        self.recordings: list[Recording] = []
        self.match = session.controller.match_descriptor(info)
        self._arm_started = threading.Event()
        self._arm_error: BaseException | None = None
        self._arm_running = False
        self._armed_discarded = 0

    def planned_camera(self) -> dict:
        """What the capacity planner needs about this camera as configured: geometry, fps, codec, duration.
        Reads the camera's limits when it can be opened (not while recording), else the descriptor's."""
        s, cfg = self.config.settings, self.config
        b = int(s.get("binning", 1)) or 1
        width = height = None
        fps = s.get("fps")
        network = None
        try:
            handle = self.session.driver().open(self.serial)
            try:
                width, height = handle.caps.width_max, handle.caps.height_max
                if fps is None:
                    node = handle.raw_node("AcquisitionFrameRate")
                    fps = node.value if node is not None and node.value else handle.caps.fps_max
                network = _network_needs(handle, s.get("stream_format"))
            finally:
                handle.close()
        except Exception as exc:  # noqa: BLE001 - in use or gone: plan from the descriptor
            log.info(f"{self.serial}: planning from the descriptor ({exc})")
            width, height = self.match.descriptor.get("sensor.width_px"), self.match.descriptor.get("sensor.height_px")
        if s.get("roi"):
            width, height = int(s["roi"][2]), int(s["roi"][3])
        elif isinstance(width, int) and isinstance(height, int):
            width, height = width // b, height // b
        else:
            width, height = 2064 // b, 1552 // b
        codec = cfg.encoder if cfg.encoder == C.FAKE_GPU_ENCODER and not C.CODECS[cfg.codec]["lossless"] else cfg.codec
        return {"serial": self.serial, "width": int(width), "height": int(height),
                "fps": float(fps or C.DEFAULT_FPS), "bytes_per_pixel": pixel_spec(cfg.pixel_format).bytes_per_pixel,
                "codec": codec, **({"network": network} if network else {}),
                "duration": cfg.duration.total_seconds() if cfg.duration is not None else None}

    def descriptor_level(self, scope: str = "record") -> str:
        """The matched descriptor's level for `scope` (record | sync): L0-L4, "inferred" or "provisional"."""
        if scope not in ("record", "sync"):
            raise ValueError(f"scope must be record or sync, not {scope!r}")
        return self.match.level(scope)

    def _check_roles(self, roles: dict) -> None:
        check_roles(self.session.controller, self.info, self.match, roles)

    def __repr__(self) -> str:
        return f"<CameraSession {self.serial} subject={self.subject_id!r} state={self.state}>"

    @property
    def recording(self) -> Recording | None:
        return self.recordings[-1] if self.recordings else None

    @property
    def state(self) -> str:
        rec = self.recording
        return ("armed" if self._arm_running else "idle") if rec is None else rec.state

    @property
    def is_recording(self) -> bool:
        rec = self.recording
        return rec is not None and rec.state in ("starting", "recording", "stopping")

    def configure(self, duration: Any = _KEEP, clock: str | None = None, codec: str | None = None,
                  encoder: str | None = None, roles: dict | None = None, pixel_format: str | None = None,
                  chunk_seconds: float | None = None, ram_buffer_bytes: int | None = None,
                  start_stop_in: dict | None = None, rotate_every: str | None = None,
                  device_ttl_inputs: dict[str, int] | None = None,
                  illum_pattern: str | None = None,
                  schedule: dict[str, str] | None = None, **settings: Any) -> None:
        """Set how the next recording is made. Every value is validated here (ProfileError naming the key;
        DurationTooLong above 24:00:00), so a bad value never reaches a camera."""
        if self.is_recording:
            raise CamrecError(f"camera {self.serial}: cannot reconfigure while recording")
        cfg = replace(self.config, roles=dict(self.config.roles), settings=dict(self.config.settings))
        if duration is not _KEEP:
            cfg.duration = parse_duration(duration)
        if clock is not None:
            if clock not in ("free-run", "external", "sync-device"):
                raise ProfileError(f"clock: {clock!r} is not free-run, external or sync-device")
            cfg.clock = clock
        if codec is not None:
            if codec not in C.CODECS:
                raise ProfileError(f"codec: {codec!r} is not one of {', '.join(C.CODECS)}")
            cfg.codec = codec
        if encoder is not None:
            if encoder not in ENCODER_CHOICES:
                raise ProfileError(f"encoder: {encoder!r} is not one of {', '.join(ENCODER_CHOICES)}")
            cfg.encoder = encoder
        if roles is not None:
            if roles:
                self._check_roles(dict(roles))
            cfg.roles = dict(roles)
        if start_stop_in is not None:
            if start_stop_in.get("mode") not in ("level", "edge") or not start_stop_in.get("device"):
                raise ProfileError("start_stop_in: needs a device URL and level or edge mode")
            cfg.start_stop_in = dict(start_stop_in)
        if device_ttl_inputs is not None:
            if any(not name or not isinstance(pin, int) or pin < 0 for name, pin in device_ttl_inputs.items()):
                raise ProfileError("device_ttl_inputs: each named input needs a non-negative pin number")
            cfg.device_ttl_inputs = dict(device_ttl_inputs)
        if illum_pattern is not None:
            if not illum_pattern or any(not c.isalnum() for c in illum_pattern):
                raise ProfileError("illum_pattern: use a nonempty sequence of state letters or digits")
            cfg.illum_pattern = illum_pattern
        if schedule is not None:
            from camrec.tools.schedule import parse_schedule

            try:
                parse_schedule(schedule)
            except ValueError as exc:
                raise ProfileError(f"schedule: {exc}") from exc
            cfg.schedule = dict(schedule)
        if pixel_format is not None:
            cfg.pixel_format = pixel_format
        if chunk_seconds is not None:
            cfg.chunk_minutes = float(chunk_seconds) / 60.0
        if ram_buffer_bytes is not None:
            cfg.ram_buffer_bytes = int(ram_buffer_bytes)
        if rotate_every is not None:
            from camrec.settings.profiles import _ROTATE_RE
            if not isinstance(rotate_every, str) or not _ROTATE_RE.fullmatch(rotate_every):
                raise ProfileError("rotate_every: use 'off', '<hours>h' or 'at HH:MM'")
            if (rotate_every.endswith("h") and float(rotate_every[:-1]) <= 0) or (
                rotate_every.startswith("at ") and
                (int(rotate_every[3:5]) > 23 or int(rotate_every[6:8]) > 59)
            ):
                raise ProfileError("rotate_every: interval must be positive and time must be HH:MM")
            cfg.rotate_every = rotate_every
        for name, value in settings.items():
            if name not in CAMERA_SETTINGS:
                raise ProfileError(f"{name}: not a camera setting ({', '.join(CAMERA_SETTINGS)})")
            cfg.settings[name] = schema.validate(name, value)
        self.config = cfg
        if schedule is not None:
            from camrec.tools.schedule import schedule_camera

            schedule_camera(self, cfg.schedule)

    def start(self, wait_for_trigger_s: float | None = None, start_anyway: bool = False) -> Path:
        """Open the camera and start recording; returns the recording folder once frames are being written."""
        if self.is_recording:
            raise CamrecError(f"camera {self.serial} is already recording")
        if self.config.clock != "free-run" and "trigger_in" not in self.config.roles:
            raise ProfileError("clock: external requires a trigger_in line")
        rec = Recording(self, replace(self.config))
        rec.armed_discarded = self._armed_discarded
        rec.start()
        self.recordings.append(rec)
        if self.config.clock == "external" and wait_for_trigger_s and not start_anyway:
            deadline = time.monotonic() + wait_for_trigger_s
            while rec.stats.acquired == 0 and time.monotonic() < deadline:
                time.sleep(0.05)
            if rec.stats.acquired == 0:
                rec.request_stop("error", "no trigger")
                rec.wait(300)
                raise RefusedByPreflight(f"no trigger on {self.config.roles['trigger_in']} — check the pulse source")
        return rec.root

    def arm(self) -> None:
        """Acquire and discard frames until the configured device input starts the recording."""
        from camrec.testing.sync_sim import find

        cfg = self.config.start_stop_in
        if cfg is None or self.is_recording or self._arm_running:
            raise CamrecError("arm requires an idle camera with start_stop_in configured")
        dev = find(cfg["device"])
        if dev is None:
            raise CamrecError(f"no sync-device adapter for {cfg['device']!r}")
        pin = int(cfg["input"])
        self._arm_running = True
        self._arm_started.clear()
        self._arm_error = None
        self._armed_discarded = 0

        def run():
            handle = None
            try:
                handle = self.session.driver().open(self.serial)
                handle.lock_fixed()
                handle.apply(base.ImageSettings())
                handle.enable_metadata(set(base.MetaField))
                handle.configure_io(base.IoConfig())
                handle.start(8 * handle.caps.width_max * handle.caps.height_max)
                while not dev.inputs.get(pin, False):
                    frame = handle.retrieve(0.1)
                    if isinstance(frame, base.Frame):
                        frame.release()
                        self._armed_discarded += 1
                    time.sleep(1 / max(1.0, self.config.settings.get("fps") or 30.0))
                handle.stop()
                handle.close()
                handle = None
                self.start()
                self._arm_started.set()
                while dev.inputs.get(pin, False) and self.is_recording:
                    time.sleep(0.025)
                self.stop("ttl")
            except BaseException as exc:
                self._arm_error = exc
                self._arm_started.set()
            finally:
                if handle is not None:
                    handle.close()
                self._arm_running = False

        threading.Thread(target=run, name=f"Arm-{self.serial}", daemon=True).start()

    def stop(self, reason: str = "user") -> bool:
        rec = self.recording
        return rec.request_stop(reason) if rec is not None else False

    def wait_finished(self, timeout: float | None = None) -> RecordingResult:
        if self._arm_running and self.recording is None:
            if not self._arm_started.wait(timeout):
                raise TimeoutError(f"camera {self.serial}: TTL start was not received")
            if self._arm_error is not None:
                raise CamrecError(f"camera {self.serial}: armed start failed: {self._arm_error}")
        rec = self.recording
        if rec is None:
            raise CamrecError(f"camera {self.serial} has not recorded")
        return rec.wait(timeout)


class Recording:
    """One recording of one camera: acquisition thread -> RAM pool -> RAW writer -> encode service."""

    def __init__(self, cam: CameraSession, cfg: RecordingConfig):
        self.cam = cam
        self.cfg = cfg
        self.session = cam.session
        self.controller = cam.session.controller
        self.env = self.controller.env
        self.info = cam.info
        self.serial = cam.serial
        self.state = "starting"
        self.root: Path | None = None
        self.rs: RecordingSession | None = None
        self.handle = None
        self.result: RecordingResult | None = None
        self.results: list[RecordingResult] = []
        self.parts: list[RecordingSession] = []
        self.error: str | None = None
        self.stop_reason: str | None = None
        self.armed_discarded = 0

        self.record_lock = threading.Lock()
        self.stop_requested = threading.Event()
        self.done = threading.Event()
        self._removed = threading.Event()
        self._camera_lock = None
        self._awake = None
        self._threads: list[threading.Thread] = []
        self._log_handler: logging.Handler | None = None

        self.stats = AcqStats()
        self.stats_lock = threading.Lock()
        self.outage_missing = 0
        self.received_index = 0
        self.last_block_id = None
        self.last_frame_id = None
        self.last_pulse_index = None
        self.first_pulse_index = None
        self.last_ts = None
        self.last_segment = None
        self.failed_since_good = 0
        self.last_frame_mono_ns: int | None = None         # when the last frame arrived ...
        self.last_capture_mono_ns: int | None = None       # ... and when it was taken (the same unless buffered)
        self._outage_from_ns: int | None = None
        self.buffered = False                              # the camera keeps frames until they arrive
        self.draining: tuple[str, str] | None = None       # (reason, detail) of a stop waiting for its last frames
        self.acquiring = False
        self._link_down = False
        self.network = None                                # capacity.Verdict for a network camera
        self._xport_last: dict[str, int] = {}      # driver transport counters at the last poll (since start())
        self._xport_t = 0.0
        self.preview_frame: np.ndarray | None = None
        self._preview_at_ns = 0
        self._ref_params: tuple[float | None, float | None] | None = None

        # duration bookkeeping (camera clock per segment, host clock across outages)
        self.duration_ns = int(cfg.duration.total_seconds() * 1e9) if cfg.duration is not None else 0
        self.rec_start_mono_ns: int | None = None
        self._seg_t0_ticks: int | None = None
        self._seg_base_ns = 0
        self._part_start_mono_ns: int | None = None
        self._next_rotation_system_ns: int | None = None
        self._part_stats_start: dict[str, int | float] = {}
        self._part_outage_start = 0
        self._clock_anchors: dict[int, dict] = {}

    # ------------------------------------------------------------------ setup

    def start(self) -> None:
        try:
            self._setup()
        except BaseException:
            self._abort_setup()
            raise
        self.state = "recording"
        self.acquiring = True
        for target, name in ((self._acquire, "Acq"), (self._monitor, "Monitor"), (self._finisher, "Finish")):
            t = threading.Thread(target=target, name=f"{name}-{self.serial}", daemon=True)
            self._threads.append(t)
            t.start()

    def _setup(self) -> None:
        ctl, info, cfg = self.controller, self.info, self.cfg
        encoder_service = ctl.encoder
        if encoder_service is None:
            from camrec.install_help import ffmpeg_fix

            raise CamrecError(ffmpeg_fix().text())

        self._camera_lock = acquire_instance_lock(ctl.camera_lock_path(info))
        if self._camera_lock is None:
            raise CameraInUse(f"camera {info.serial} is in use by another camrec instance")
        self._camera_lock.write_text(f"pid={os.getpid()}\n")

        handle = self.handle = self.cam.session.driver().open(info.serial)
        violations = handle.lock_fixed()
        if violations:
            # v5.4: a recording with silently changing brightness is worse than none
            raise CamrecError(
                f"camera {info.serial} did not accept fixed settings ({'; '.join(violations)}). Close pylon Viewer "
                "and any other camera program, unplug/replug the camera, and start again.")
        s = cfg.settings
        b = int(s.get("binning", 1))
        applied = handle.apply(base.ImageSettings(
            exposure_us=float(s.get("exposure_us", schema.get("exposure_us").default)),
            gain_db=float(s.get("gain_db", schema.get("gain_db").default)),
            fps=float(s["fps"]) if s.get("fps") is not None else None,
            binning=(b, b), binning_mode=s.get("binning_mode", schema.get("binning_mode").default),
            roi=tuple(s["roi"]) if s.get("roi") else None, pixel_format=cfg.pixel_format,
            stream_format=s.get("stream_format"), stream_quality=s.get("stream_quality"),
            ttl_start=bool(s.get("ttl_start")), pre_trigger_s=float(s.get("pre_trigger_s") or 0.0)))
        if s.get("ttl_start") and not handle.caps.buffered:
            raise CamrecError(f"{info.serial}: this camera cannot start a recording by its own TTL line (ttl_start)")
        for w in applied.warnings:
            log.warning(f"{info.serial}: {w}")
        try:
            self.pixel = pixel_spec(str(applied.values.get("pixel_format")))
        except ValueError as exc:
            raise CamrecError(f"{info.serial}: {exc}") from exc
        if self.pixel.name != cfg.pixel_format:
            raise CamrecError(f"{info.serial}: requested {cfg.pixel_format}, camera applied {self.pixel.name}")
        self.applied = applied.values
        _x, _y, self.width, self.height = (int(v) for v in applied.values["roi"])
        self.fps = float(applied.values.get("fps") or s.get("fps") or C.DEFAULT_FPS)
        self.period_ns = 1e9 / max(self.fps, 0.1)
        self._ref_params = (applied.values.get("exposure_us"), applied.values.get("gain_db"))
        self.buffered = handle.caps.buffered
        self.metadata = handle.enable_metadata(set(base.MetaField))
        handle.configure_io(base.IoConfig(roles=cfg.roles, clock=cfg.clock))
        self.tick_hz = handle.caps.tick_hz if base.MetaField.TIMESTAMP in self.metadata else None
        self.descriptor = descriptors.resolve(self.cam.match, info, handle)
        handle.on_removed(self._removed.set)

        # RAM pool (v5.4 sizing, capped at POOL_MAX_SECONDS of video)
        fb = self.pixel.frame_bytes(self.width, self.height)
        pool_bytes = cfg.ram_buffer_bytes or ctl.auto_pool_bytes()
        n = max(C.POOL_MIN_FRAMES, min(int(pool_bytes // fb), int(self.fps * POOL_MAX_SECONDS)))
        avail = available_ram_bytes()
        from camrec.testing.rig import FakeRig
        rig = FakeRig.from_env(self.env)
        if rig is not None:
            avail = int((rig.machine or {}).get("ram_available_bytes", 4 << 30))
        if avail is not None and n * fb + C.RAM_HEADROOM_BYTES > avail:
            n2 = int((avail - C.RAM_HEADROOM_BYTES) // fb)
            if n2 < C.POOL_MIN_FRAMES:
                raise RefusedByPreflight(
                    f"not enough free RAM for the recording buffer: {mib(avail):,.0f} MiB free, need >= "
                    f"{mib(C.POOL_MIN_FRAMES * fb + C.RAM_HEADROOM_BYTES):,.0f} MiB")
            log.warning(f"{info.serial}: RAM buffer reduced to {n2} frames ({mib(n2 * fb):,.0f} MiB): low free RAM.")
            n = n2
        pool = FramePool(n, self.height, self.width, dtype=self.pixel.dtype, channels=self.pixel.channels)
        self._ram_key = f"{info.serial}:{id(self)}"
        locked = ram_budget.lock(self._ram_key, pool.buffers)
        total = n * fb
        self.ram_pool = {"bytes": total, "frames": n, "locked_bytes": locked,
                         "lock": "locked" if locked >= total else ("partial" if locked else "unlocked")}

        # Encoder settings are fixed for the whole recording (the chunks join by stream copy).
        if cfg.encoder == C.FAKE_GPU_ENCODER and not C.CODECS[cfg.codec]["lossless"]:
            enc, preset, crf, why = self._fake_gpu_binding(cfg)
        else:
            choice = cfg.encoder if cfg.encoder in ("auto", "cpu", "gpu") else "auto"
            enc, preset, crf, why = choose_encoder(cfg.codec, choice, self.width, self.height, self.fps,
                                                   saved_speed_table(), None)
        self.encoder_binding = {"encoder": enc, "preset": preset, "crf": crf,
                                "ffmpeg_version": encoder_service.version_line, "choice": cfg.encoder,
                                "reason": why, "label": encoder_label(cfg.codec, enc, preset, crf)}

        # hard capacity rules (a)-(c) for this camera (plan §7.3); warnings are the session pre-flight's job
        from camrec import capacity
        plan_cam = {"serial": info.serial, "width": self.width, "height": self.height, "fps": self.fps,
                    "bytes_per_pixel": self.pixel.bytes_per_pixel,
                    "codec": enc if enc == C.FAKE_GPU_ENCODER else cfg.codec,
                    "duration": cfg.duration.total_seconds() if cfg.duration is not None else None}
        network = _network_needs(handle, self.applied.get("stream_format"))
        if network:
            self.network = capacity.network_verdict([{**plan_cam, "network": network}])
            if self.network.level != "ok":
                log.warning(f"network [{self.network.level}]: {self.network.message}")
        machine = capacity.measure_machine(ctl.output_dir, self.env, disk_test=False)
        hard = capacity.hard_refusals([plan_cam], ctl.output_dir, None, cfg.codec, machine)
        if hard:
            raise RefusedByPreflight(f"{info.serial}: " + " ".join(v.message for v in hard), hard)

        # folders
        folder = self.session.ensure_folder()
        stamp_txt = datetime.now().strftime("%Y%m%d_%H%M%S")
        root = self.root = unique_dir(folder, f"{sanitize_name(self.cam.subject_id)}_{sanitize_name(info.serial)}"
                                              f"_{stamp_txt}")
        free = free_bytes(root, self.env)
        if free < C.DISK_RESERVE_BYTES:
            raise RefusedByPreflight(f"only {free / 1e9:.1f} GB free on the recording disk; "
                                     f"{C.DISK_RESERVE_BYTES / 1e9:.1f} GB must stay free")

        camera_info = {"vendor": info.vendor, "model": info.model, "serial": info.serial,
                       "interface": info.interface, "firmware": info.firmware, "route": info.route,
                       "sdk_version": info.sdk_version, "timestamp_tick_frequency_hz": self.tick_hz,
                       "metadata_fields": sorted(m.value for m in self.metadata)}
        settings = {**{k: v for k, v in applied.values.items()}, "binning_mode": s.get("binning_mode", "Average"),
                    "chunk_minutes": cfg.chunk_minutes, "subject_id": self.cam.subject_id}
        rs = self.rs = RecordingSession(root, self.width, self.height, self.fps, cfg.chunk_minutes, 0, pool,
                                        camera_info, settings, codec=cfg.codec, preset=preset, crf=crf, encoder=enc)
        self.parts.append(rs)
        rs.owns_pool = cfg.rotate_every == "off"
        rs.staging.mkdir(parents=True, exist_ok=True)
        marker = acquire_instance_lock(rs.staging / C.ACTIVE_MARKER)
        if marker is None:          # a brand-new folder: cannot happen unless something is badly wrong
            raise CamrecError(f"{root}: could not take the recording lock")
        marker.write_text(f"pid={os.getpid()}\nhost_utc={utc_iso_ns(time.time_ns())}\n")
        rs.active_lock = marker
        rs.summary_extra = lambda summary, part=rs: self._summary_fields(summary, part)
        try:
            self._awake = hold_keep_awake()
        except Exception as exc:  # noqa: BLE001 - report a degraded service; keep recording
            log.warning(f"{info.serial}: keep-awake service unavailable: {exc}")

        fh = logging.FileHandler(root / "recording.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter(LOG_FORMAT, LOG_DATEFMT))
        log.addHandler(fh)
        rs.log_handler = self._log_handler = fh

        atomic_write_json(root / "session.json", stamp(self._session_json(camera_info, settings, n)))
        (root / "camera_model.resolved.toml").write_text(descriptors.to_toml(self.descriptor), encoding="utf-8")
        try:
            handle.snapshot_config(root / "camera_config.json")
        except Exception as exc:  # noqa: BLE001 - a missing snapshot never stops a recording
            log.warning(f"{info.serial}: camera configuration snapshot failed: {exc}")
        self.session.register_recording(self)

        writer = RawChunkWriter(rs, encoder_service, self.controller.post_event, self._writer_stop)
        rs.writer = writer
        writer.start()
        encoder_service.attach(root, lambda ev, part=rs: self._offer_event_to(part, ev),
                               gpu_fail_on_chunk=self._fake_gpu_fault(),
                               ffmpeg_version_change_on_chunk=self._fake_ffmpeg_fault())
        self._queue_event("recording_started",
                          f"{self.width}x{self.height} {self.pixel.name} @ {self.fps:g} fps, {cfg.codec} "
                          f"({self.encoder_binding['label']}), duration "
                          f"{schema.format_duration(cfg.duration)}")
        if self.network is not None and self.network.level != "ok":
            self._queue_event("network_capacity", self.network.message)
        nbuf = int(np.clip(C.PYLON_BUFFER_BYTES // max(1, fb), C.PYLON_BUFFER_MIN, C.PYLON_BUFFER_MAX))
        self.buffers_bytes = nbuf * fb
        handle.start(self.buffers_bytes)
        self._schedule_rotation(time.time_ns())
        log.info(f"RECORDING STARTED {info.serial}: {root} | {self.width}x{self.height} @ {self.fps:g} fps | "
                 f"RAM pool {n} frames ({mib(total):,.0f} MiB, {self.ram_pool['lock']}) | "
                 f"{self.encoder_binding['label']}")

    def _session_json(self, camera_info: dict, settings: dict, pool_frames: int,
                      rs: RecordingSession | None = None) -> dict:
        cfg, fb = self.cfg, self.pixel.frame_bytes(self.width, self.height)
        rs = rs or self.rs
        return {
            "app_version": __version__,
            "application": f"camrec {__version__}",
            "started_utc": utc_iso_ns(rs.start_system_ns),
            "subject_id": self.cam.subject_id,
            "session": self.session.folder.name,
            "camera": camera_info,
            "pixel": {"pfnc": self.pixel.name, "significant_bits": self.pixel.significant_bits,
                      "ffmpeg_pix_fmt": self.pixel.ffmpeg_pix_fmt, "cfa_pattern": self.pixel.cfa_pattern},
            "descriptor": descriptors.summary_fields(self.descriptor),
            "settings": settings,
            "duration": self._duration_dict(),
            "rotation": {"index": len(self.parts) - 1, "rotate_every": cfg.rotate_every},
            "clock": {"mode": cfg.clock, "roles": cfg.roles},
            "encoder_binding": {k: self.encoder_binding[k] for k in ("encoder", "preset", "crf", "ffmpeg_version")},
            "ram_pool": {"bytes": self.ram_pool["bytes"], "lock": self.ram_pool["lock"]},
            # v5.4's block: recovery and the join read it
            "recording": {
                "width": self.width, "height": self.height, "fps": self.fps, "frame_bytes": fb,
                "raw_rate_MBps": fb * self.fps / 1e6, "chunk_minutes": cfg.chunk_minutes,
                "frames_per_chunk": rs.frames_per_chunk,
                "max_duration_s": cfg.duration.total_seconds() if cfg.duration else 0,
                "ram_pool_frames": pool_frames, "driver_buffers_bytes": None, "fsync_interval_s": C.FSYNC_INTERVAL_S,
                "codec": cfg.codec, "encoder": self.encoder_binding["encoder"],
                "gpu": C.is_gpu_encoder(self.encoder_binding["encoder"]), "encoder_choice": cfg.encoder,
                "encoder_reason": self.encoder_binding["reason"], "preset": self.encoder_binding["preset"],
                "crf": self.encoder_binding["crf"], "lossless": C.CODECS[cfg.codec]["lossless"],
                "encoder_args": encoder_args(cfg.codec, self.encoder_binding["preset"], self.encoder_binding["crf"],
                                             self.width, self.height, self.encoder_binding["encoder"]),
                "container": C.VIDEO_CONTAINER, "joined_container": C.CODECS[cfg.codec]["joined_ext"].lstrip("."),
                C.JOIN_MARK: True,
            },
            "software": {"python": sys.version, "numpy": np.__version__, "ffmpeg": self.encoder_binding["ffmpeg_version"],
                         "driver": self.info.route, "sdk": self.info.sdk_version},
        }

    def _duration_dict(self) -> dict:
        d = self.cfg.duration
        return {"mode": "free", "seconds": None} if d is None else {"mode": "fixed", "seconds": int(d.total_seconds())}

    def _schedule_rotation(self, now_system_ns: int) -> None:
        rule = self.cfg.rotate_every
        if not rule.startswith("at "):
            return
        hour, minute = (int(x) for x in rule[3:].split(":"))
        now = datetime.fromtimestamp(now_system_ns / 1e9).astimezone()
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        self._next_rotation_system_ns = int(target.timestamp() * 1e9)

    def _rotation_due(self, system_ns: int, mono_ns: int) -> bool:
        rule = self.cfg.rotate_every
        if rule == "off" or self._part_start_mono_ns is None:
            return False
        if rule.startswith("at "):
            return self._next_rotation_system_ns is not None and system_ns >= self._next_rotation_system_ns
        return mono_ns - self._part_start_mono_ns >= int(float(rule[:-1]) * 3600 * 1e9)

    def _rotate(self, system_ns: int, mono_ns: int, segment: int) -> bool:
        """Prepare the next writer, then put END behind every old frame before routing the next frame."""
        old = self.rs
        new = None
        try:
            folder = self.session.ensure_folder()
            root = unique_dir(folder, f"{sanitize_name(self.cam.subject_id)}_{sanitize_name(self.serial)}"
                                      f"_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
            if free_bytes(root, self.env) < C.DISK_RESERVE_BYTES:
                raise RefusedByPreflight("disk reserve reached while preparing rotation")
            binding = self.encoder_binding
            new = RecordingSession(root, self.width, self.height, self.fps, self.cfg.chunk_minutes, 0,
                                   old.pool, old.camera_info, old.settings, codec=self.cfg.codec,
                                   preset=binding["preset"], crf=binding["crf"], encoder=binding["encoder"])
            new.owns_pool = False
            if segment in self._clock_anchors:
                new.anchors[segment] = dict(self._clock_anchors[segment])
            new.staging.mkdir(parents=True, exist_ok=True)
            marker = acquire_instance_lock(new.staging / C.ACTIVE_MARKER)
            if marker is None:
                raise CamrecError(f"{root}: could not take the recording lock")
            marker.write_text(f"pid={os.getpid()}\nhost_utc={utc_iso_ns(system_ns)}\n")
            new.active_lock = marker
            new.summary_extra = lambda summary, part=new: self._summary_fields(summary, part)
            fh = logging.FileHandler(root / "recording.log", encoding="utf-8")
            fh.setFormatter(logging.Formatter(LOG_FORMAT, LOG_DATEFMT))
            log.addHandler(fh)
            new.log_handler = fh
            session_data = self._session_json(old.camera_info, old.settings, old.pool.n, rs=new)
            session_data["rotation"]["index"] = len(self.parts)
            session_data["rotation"]["previous"] = old.root.name
            atomic_write_json(root / "session.json", stamp(session_data))
            (root / "camera_model.resolved.toml").write_text(descriptors.to_toml(self.descriptor),
                                                              encoding="utf-8")
            try:
                self.handle.snapshot_config(root / "camera_config.json")
            except Exception as exc:  # noqa: BLE001 - metadata failure must not discard a frame
                log.warning(f"{self.serial}: rotated camera snapshot failed: {exc}")
            writer = RawChunkWriter(new, self.controller.encoder, self.controller.post_event, self._writer_stop)
            writer.segment = segment
            new.writer = writer
            self.controller.encoder.attach(root, lambda ev, part=new: self._offer_event_to(part, ev),
                                           gpu_fail_on_chunk=self._fake_gpu_fault(),
                                           ffmpeg_version_change_on_chunk=self._fake_ffmpeg_fault())
            with self.record_lock:
                if not old.accepting or self.stop_requested.is_set():
                    self.controller.encoder.detach(root)
                    new.active_lock.release()
                    log.removeHandler(fh)
                    fh.close()
                    return False
                writer.start()
                with self.stats_lock:
                    end_stats = dict(self.stats.__dict__)
                old._acq_start = self._part_stats_start
                old._acq_end = end_stats
                old._outage_start = self._part_outage_start
                old._outage_end = self.outage_missing
                old.stop_reason = "rotation"
                old.accepting = False
                old.q.put(EventItem("recording_stopped", "rotation"))
                old.q.put(_END)
                self.parts.append(new)
                self.rs = new
                self._part_stats_start = end_stats
                self._part_outage_start = self.outage_missing
            self._part_start_mono_ns = mono_ns
            self._schedule_rotation(system_ns)
            self.session.log_event("recording_rotated", f"{old.root.name} -> {root.name}", serial=self.serial)
            self._queue_event("recording_started", f"rotated from {old.root.name}")
            if segment in new.anchors:
                self._queue_event("clock_anchor", f"continued segment={segment} from {old.root.name}")
            return True
        except Exception as exc:  # noqa: BLE001 - the current writer remains the authoritative sink
            self.error = f"rotation failed: {exc}"
            log.error(f"{self.serial}: rotation failed; stopping after the current frame: {exc}")
            if new is not None:
                if new.writer is None or new.writer.thread is None:
                    if new.active_lock is not None:
                        new.active_lock.release()
                    if new.log_handler is not None:
                        log.removeHandler(new.log_handler)
                        new.log_handler.close()
                    self.controller.encoder.detach(new.root)
                else:
                    new.stop_reason = "error"
                    new.accepting = False
                    new.q.put(_END)
                    if new not in self.parts:
                        self.parts.append(new)
            return False

    def _abort_setup(self) -> None:
        self.state = "failed"
        rs = self.rs
        key = getattr(self, "_ram_key", None)
        if key is not None:
            if rs is not None and rs.writer is not None:     # the writer still drains the pool
                threading.Thread(target=lambda: (rs.finished.wait(), ram_budget.release(key)),
                                 name=f"RamRelease-{self.serial}", daemon=True).start()
            else:
                ram_budget.release(key)
        if rs is not None and rs.writer is not None:
            self.request_stop("error")
        elif rs is not None:
            if rs.active_lock is not None:
                rs.active_lock.release()
            if self._log_handler is not None:
                log.removeHandler(self._log_handler)
                self._log_handler.close()
        if self.handle is not None:
            try:
                self.handle.close()
            except Exception:  # noqa: BLE001
                pass
        if self._camera_lock is not None:
            self._camera_lock.release()
        if self._awake is not None and (rs is None or rs.writer is None):
            self._awake.release()
        self.done.set()

    # ------------------------------------------------------------------ events and stop

    def _queue_event(self, kind: str, detail: str = "", count: int = 1) -> bool:
        return self._offer_event(EventItem(kind, detail, count))

    def _offer_event(self, ev: EventItem) -> bool:
        """Into the live writer's queue while it accepts items; False once it no longer does (the caller then
        appends to the files after the writer has closed them)."""
        return self._offer_event_to(self.rs, ev)

    def _offer_event_to(self, rs: RecordingSession | None, ev: EventItem) -> bool:
        if rs is None:
            return False
        with self.record_lock:
            if rs.accepting:
                rs.q.put(ev)
                return True
        rs.finished.wait(60.0)
        return False

    def request_stop(self, reason: str, detail: str = "", at_once: bool = False) -> bool:
        """Non-blocking. The writer drains everything queued before _END.

        A buffered camera may still hold frames taken before this moment. They belong to the recording, so unless
        `at_once` is set it is told to take no more and the recording ends when the last of them has arrived."""
        rs = self.rs
        if rs is None:
            return False
        if self.buffered and not at_once and reason in DRAIN_REASONS and self.acquiring:
            return self._begin_drain(reason, detail)
        with self.record_lock:
            if not rs.accepting:
                return False
            rs.accepting = False
            self.stop_reason = rs.stop_reason = reason
            with self.stats_lock:
                rs._acq_end = dict(self.stats.__dict__)
            rs._acq_start = self._part_stats_start
            rs._outage_start = self._part_outage_start
            rs._outage_end = self.outage_missing
            rs.q.put(EventItem("stop_requested", f"{reason}{': ' + detail if detail else ''}"))
            rs.q.put(EventItem("recording_stopped", reason))
            rs.q.put(_END)
        self.stop_requested.set()
        self.state = "stopping"
        log.info(f"RECORDING STOP {self.serial} ({reason}{': ' + detail if detail else ''}); RAW writer draining "
                 f"{rs.pool.used()} buffered frame(s).")
        return True

    def _begin_drain(self, reason: str, detail: str) -> bool:
        with self.record_lock:
            if self.draining is not None or not self.rs.accepting:
                return False
            self.draining = (reason, detail)
        self.state = "stopping"
        self._queue_event("receiving_backlog", f"stopping ({reason}{': ' + detail if detail else ''}); receiving what "
                                               "the camera still holds")
        log.info(f"RECORDING STOP {self.serial} ({reason}): waiting for the frames the camera still holds")

        def finish():
            try:
                self.handle.finish()
            except Exception as exc:  # noqa: BLE001 - never leave a recording that cannot be stopped
                log.error(f"{self.serial}: the camera could not be stopped cleanly: {exc}")
                self.request_stop(reason, str(exc), at_once=True)

        threading.Thread(target=finish, name=f"Finish-{self.serial}", daemon=True).start()
        return True

    def give_up_waiting(self) -> bool:
        """End a recording that is waiting for a buffered camera now. The camera's remaining frames are not recorded."""
        if self.draining is None:
            return False
        reason, _detail = self.draining
        pending = self.flow().pending
        if pending:
            self._queue_event("frames_not_received", "the wait for the camera was ended by the user", pending)
            with self.stats_lock:
                self.stats.gaps += pending
                self.stats.transport_drops += pending
        return self.request_stop(reason, "remaining frames given up", at_once=True)

    def flow(self) -> base.FlowState:
        """What the camera is doing right now; always "live" for cameras without a buffer of their own."""
        if self.buffered and self.handle is not None:
            try:
                return self.handle.flow()
            except Exception:  # noqa: BLE001 - a state for display must not stop anything
                pass
        return base.FlowState("live")

    def _writer_stop(self, why: str) -> None:
        self.request_stop("error", why)

    # ------------------------------------------------------------------ acquisition

    def _acquire(self) -> None:
        win_set_thread_priority(THREAD_PRIORITY_HIGHEST)
        try:
            while not self.stop_requested.is_set():
                reason = self._grab_until_lost()
                if reason is None or self.stop_requested.is_set():
                    break
                if self.draining is not None:
                    # Nothing more is wanted from the camera than what it held, and that is gone.
                    self._acquisition_lost(reason)
                    self.request_stop(self.draining[0], f"while waiting for the last frames: {reason}", at_once=True)
                    break
                self._acquisition_lost(reason)
                if not self._reconnect():
                    break
        except Exception:
            self.error = "acquisition thread crashed:\n" + traceback.format_exc()
            log.critical(f"{self.serial}: {self.error}")
            self.request_stop("error", "acquisition thread crashed")
        finally:
            self.acquiring = False
            try:
                self.handle.stop()
                self.handle.close()
            except Exception:  # noqa: BLE001
                pass
            if self._camera_lock is not None:
                self._camera_lock.release()

    def _grab_until_lost(self) -> str | None:
        stall_ns = int(max(C.NO_FRAME_STALL_S, 5.0 / max(self.fps, 0.1)) * 1e9)
        start_ns = host_ns()
        quiet_since = start_ns if self.buffered else 0      # when a buffered camera last had a good reason to send nothing
        consecutive_errors = 0
        timeout_s = C.RETRIEVE_TIMEOUT_MS / 1000.0
        while not self.stop_requested.is_set():
            if self._removed.is_set():
                return "camera device removed (disconnect)"
            try:
                res = self.handle.retrieve(timeout_s)
            except base.DeviceLost as exc:
                return f"camera lost: {exc}"
            except Exception as exc:  # noqa: BLE001
                if self.stop_requested.is_set():
                    return None
                with self.stats_lock:
                    self.stats.acquisition_errors += 1
                RL.log("acq_exc", logging.WARNING, f"{self.serial}: acquisition exception: {exc}", 5)
                if host_ns() - (self.last_frame_mono_ns or start_ns) > stall_ns:
                    return f"no frame for > {stall_ns / 1e9:.1f} s after errors: {exc}"
                time.sleep(0.005)
                continue
            if isinstance(res, base.Timeout):
                with self.stats_lock:
                    self.stats.timeouts += 1
                if self._camera_is_busy():
                    start_ns = quiet_since = host_ns()
                    continue
                if host_ns() - max(self.last_frame_mono_ns or start_ns, quiet_since) > stall_ns:
                    return f"no frame for > {stall_ns / 1e9:.1f} s (camera stall)"
                continue
            if isinstance(res, base.EndOfStream):
                return self._stream_ended(res)
            if isinstance(res, base.GrabFailed):
                self._grab_failed(res)
                continue
            if time.monotonic() - self._xport_t >= 1.0:
                self._xport_t = time.monotonic()
                self._poll_transport()
            try:
                self._process(res)
                consecutive_errors = 0
            except Exception as exc:  # noqa: BLE001
                consecutive_errors += 1
                with self.stats_lock:
                    self.stats.acquisition_errors += 1
                RL.log("proc_exc", logging.ERROR, f"{self.serial}: frame processing error: {exc}", 5)
                if consecutive_errors >= 30:
                    return f"30 consecutive frame-processing errors: {exc}"
            finally:
                res.release()
        return None

    def _camera_is_busy(self) -> bool:
        """No frame arrived: does a buffered camera have a reason that loses nothing? Logs changes of its link."""
        if not self.buffered:
            return False
        state = self.flow().state
        down = state == "link_down"
        if down != self._link_down:
            self._link_down = down
            if down:
                log.warning(f"{self.serial}: connection to the camera lost; it goes on recording into its buffer")
                self._queue_event("link_down", "the camera keeps recording into its buffer")
                self.controller.post_event("link_down", serial=self.serial, severity="WARN")
        return state in ("link_down", "catching_up", "waiting")

    def _link_restored(self) -> None:
        self._link_down = False
        flow = self.flow()
        log.warning(f"{self.serial}: connection to the camera is back; receiving {flow.pending} buffered frame(s)")
        self._queue_event("link_restored", f"{flow.pending} buffered frame(s) to receive")

    def _stream_ended(self, end: base.EndOfStream) -> str | None:
        """The last frame of a buffered camera has arrived. None ends the acquisition; a text means it was lost."""
        if end.trailing_missing:
            with self.stats_lock:
                self.stats.gaps += end.trailing_missing
                self.stats.camera_drops += end.trailing_missing
            self._queue_event("frame_gap", "camera: dropped after the last frame it delivered", end.trailing_missing)
        if self.draining is not None:
            self.request_stop(*self.draining, at_once=True)
            return None
        if end.reason == "ttl":
            self.request_stop("ttl", at_once=True)
            return None
        return f"the camera ended the stream: {end.reason}"

    # driver counter -> (AcqStats field, event or None, log level); v5.4 `_poll_pylon_stats`
    _XPORT = (("missed", "pylon_missed", "pylon_missed", logging.ERROR),
              ("failed_buffers", "pylon_failed_buffers", "pylon_failed", logging.ERROR),
              ("camera_dropped", "cam_reported_drops", None, logging.ERROR),
              ("link_errors", "usb_link_errors", "usb_link_errors", logging.WARNING),
              ("phy_errors", "usb_phy_errors", "usb_phy_errors", logging.WARNING))

    def _poll_transport(self) -> None:
        """Deltas of the driver's loss and link counters (None = the route cannot say) into the stats and events.
        They cross-check the FrameID/BlockID accounting; they never add to the counted loss themselves."""
        try:
            st = self.handle.stats()
        except Exception:  # noqa: BLE001
            return
        for key, field_name, event, level in self._XPORT:
            v = getattr(st, key, None)
            if v is None:
                continue
            d = int(v) - self._xport_last.get(key, 0)
            self._xport_last[key] = int(v)
            if d <= 0:
                continue
            with self.stats_lock:
                setattr(self.stats, field_name, getattr(self.stats, field_name) + d)
            RL.log(f"xport_{key}", level, f"{self.serial}: driver reports {key.replace('_', ' ')} +{d}", 5)
            if event is not None and self.rs is not None and self.rs.accepting:
                self._queue_event(event, key, d)

    def _grab_failed(self, res: base.GrabFailed) -> None:
        if res.block_id is not None and (self.last_block_id is None or res.block_id > self.last_block_id):
            self.last_block_id = res.block_id
        self.failed_since_good += 1          # its FrameID is used up: don't count it twice
        with self.stats_lock:
            self.stats.grab_failures += 1
        RL.log("grab_fail", logging.ERROR, f"{self.serial}: GRAB FAILURE (frame lost): {res.reason}", 2)
        self._queue_event("grab_failed", res.reason)

    def _process(self, frame: base.Frame) -> None:
        m = frame.meta
        system_ns = time.time_ns()
        mono_ns = arrived_ns = host_ns()
        m.host_ns_at_retrieve = arrived_ns
        if m.host_ns_at_capture is not None:
            # A frame from a camera's buffer may be minutes old: its host times are those of its capture.
            mono_ns = min(m.host_ns_at_capture, arrived_ns)
            system_ns -= arrived_ns - mono_ns
        if self._link_down:
            self._link_restored()
        if self.last_segment is not None and (m.segment != self.last_segment or m.tick_reset):
            self.last_block_id = self.last_frame_id = self.last_ts = None
            self.last_pulse_index = None
            self._seg_t0_ticks = None
        self.last_segment = m.segment
        if self._outage_from_ns is not None:
            gap_s = (mono_ns - self._outage_from_ns) / 1e9
            est = max(0, int(round(gap_s * self.fps)) - 1)
            self._outage_from_ns = None
            if est:
                self.outage_missing += est
                self._queue_event("frame_gap", f"transport: about {est} frame(s) during a {gap_s:.1f} s "
                                               "camera outage (estimated from the host clock)", est)
        self._check_fixed_params(m.exposure_us, m.gain_db)
        if m.crc_ok is False:
            with self.stats_lock:
                self.stats.crc_errors += 1
            self._queue_event("crc_error", f"block_id={m.block_id}")
        self._check_continuity(m.block_id, m.frame_id, m.camera_ts_ticks)
        if self.cfg.clock != "free-run" and m.trigger_counter is not None:
            if self.first_pulse_index is None:
                self.first_pulse_index = m.trigger_counter
            if self.last_pulse_index is not None:
                gap = max(0, m.trigger_counter - self.last_pulse_index - 1)
                if gap:
                    with self.stats_lock:
                        self.stats.missed_triggers += gap
                    self._queue_event("missed_trigger", f"pulse {self.last_pulse_index}->{m.trigger_counter}", gap)
            self.last_pulse_index = m.trigger_counter
        self.last_frame_mono_ns = arrived_ns
        self.last_capture_mono_ns = mono_ns
        idx = self.received_index
        self.received_index += 1
        if self.rec_start_mono_ns is None:
            self.rec_start_mono_ns = mono_ns

        arr = frame.pixels
        if (m.pixel_format != self.pixel.name or arr.dtype != self.pixel.dtype or
                arr.shape != self.pixel.shape(self.width, self.height)):
            raise RuntimeError(f"unexpected {m.pixel_format} frame buffer {arr.dtype} {arr.shape}; "
                               f"expected {self.pixel.name} {self.pixel.dtype} "
                               f"{self.pixel.shape(self.width, self.height)}")
        self._record_frame(arr, m, idx, system_ns, mono_ns)
        if arrived_ns - self._preview_at_ns >= 200_000_000:
            # A small, owned copy: the driver buffer is returned after this call.
            step = max(1, int(np.ceil(max(arr.shape[:2]) / 640)))
            preview = arr[::step, ::step]
            if preview.dtype == np.uint16:
                preview = np.right_shift(preview, max(0, self.pixel.significant_bits - 8)).astype(np.uint8)
            self.preview_frame = np.array(preview, copy=True, order="C")
            self._preview_at_ns = arrived_ns
        with self.stats_lock:
            self.stats.acquired += 1
            self.stats.last_block_id = m.block_id
        self._check_duration(m.camera_ts_ticks, mono_ns)

    def _record_frame(self, arr: np.ndarray, m: base.FrameMeta, idx: int, system_ns: int, mono_ns: int) -> None:
        if self._part_start_mono_ns is None:
            self._part_start_mono_ns = mono_ns
        if m.camera_ts_ticks is not None and self.tick_hz and m.segment not in self._clock_anchors:
            self._clock_anchors[m.segment] = {
                "segment": m.segment, "anchor_ticks": m.camera_ts_ticks,
                "anchor_tick_frequency_hz": self.tick_hz, "anchor_system_time_ns": system_ns,
                "anchor_system_utc": utc_iso_ns(system_ns), "anchor_host_ns": mono_ns,
                "anchor_frame_id": m.frame_id, "anchor_received_index": idx,
            }
        rotation_failed = False
        if self._rotation_due(system_ns, mono_ns) and not self.stop_requested.is_set():
            rotation_failed = not self._rotate(system_ns, mono_ns, m.segment)
        rs = self.rs
        if not rs.accepting:
            return
        bufs = rs.pool.buffers          # stays valid even if the pool is released meanwhile
        if not bufs:
            return
        if arr.shape != rs.shape:
            RL.log("geom", logging.CRITICAL, f"{self.serial}: frame size changed; stopping the recording.", 5)
            self.request_stop("error", "frame size changed during recording")
            return
        slot = rs.pool.acquire(None)
        if slot is None:
            # Disk is behind: hold this frame (the driver buffers take the next ones); any camera-side drop is
            # then counted from FrameID.
            RL.log("pool_full", logging.WARNING, f"{self.serial}: RAM buffer FULL: the disk writer is behind.", 5)
            t0 = time.monotonic()
            while slot is None:
                if self.stop_requested.is_set() or not rs.accepting:
                    return
                slot = rs.pool.acquire(0.05)
            waited = time.monotonic() - t0
            with self.stats_lock:
                self.stats.pool_waits += 1
                self.stats.pool_wait_max_s = max(self.stats.pool_wait_max_s, waited)
            if waited > 0.2:
                self._queue_event("ram_buffer_full_wait", f"{waited:.2f}s")
        np.copyto(bufs[slot], arr)
        ts = m.camera_ts_ticks
        pkt = FramePacket(
            slot=slot, array=bufs[slot], received_index=idx, block_id=m.block_id, frame_id=m.frame_id,
            camera_timestamp_ticks=ts,
            camera_timestamp_s=(ts / self.tick_hz) if (ts is not None and self.tick_hz) else None,
            system_time_ns=system_ns, monotonic_ns=mono_ns, exposure_us=m.exposure_us, gain_db=m.gain_db,
            crc_ok=m.crc_ok, width=m.width, height=m.height, offset_x=m.offset_x, offset_y=m.offset_y,
            pixel_format=self.pixel.name,
            illum_state=(self.cfg.illum_pattern[m.trigger_counter % len(self.cfg.illum_pattern)]
                         if self.cfg.illum_pattern and m.trigger_counter is not None else ""),
            pulse_index=m.trigger_counter if self.cfg.clock != "free-run" else None,
            line_status=m.line_status)
        with self.record_lock:
            ok = rs.accepting
            if ok:
                rs.q.put(pkt)
        if not ok:
            rs.pool.release(slot)
        if rotation_failed:
            self.request_stop("error", "rotation failed")

    def _fake_gpu_binding(self, cfg) -> tuple[str, str, float, str]:
        from camrec.testing import fake_gpu
        if not fake_gpu.enabled(self.env):
            raise CamrecError(f"{self.serial}: encoder 'fakegpu' exists only on a fake rig with fake_gpu set")
        if cfg.codec != fake_gpu.ENCODER.codec_family:
            raise CamrecError(f"{self.serial}: the fake GPU encodes {fake_gpu.ENCODER.codec_family} only, "
                              f"not {cfg.codec}")
        return C.FAKE_GPU_ENCODER, "safe", float(C.CODECS[cfg.codec]["crf"]), "fake GPU (test rig)"

    def _fake_gpu_fault(self) -> int | None:
        """The rig's `gpu_fail_on_chunk` for this camera (None on real hardware)."""
        if self.encoder_binding["encoder"] != C.FAKE_GPU_ENCODER:
            return None
        from camrec.testing.rig import FakeRig
        rig = FakeRig.from_env(self.env)
        return rig.fault(self.serial).gpu_fail_on_chunk if rig is not None else None

    def _fake_ffmpeg_fault(self) -> int | None:
        """Test rig only: simulate a changed FFmpeg build in later chunk metadata."""
        from camrec.testing.rig import FakeRig
        rig = FakeRig.from_env(self.env)
        return rig.fault(self.serial).ffmpeg_version_change_on_chunk if rig is not None else None

    def _check_duration(self, ts: int | None, mono_ns: int) -> None:
        """Frame-exact stop: the frame whose camera time reaches start + duration is the last one (a frame
        covers one period, so N frames cover N periods)."""
        if not self.duration_ns or not self.rs.accepting:
            return
        if ts is not None and self.tick_hz:
            if self._seg_t0_ticks is None:
                self._seg_t0_ticks = ts
                self._seg_base_ns = 0 if mono_ns == self.rec_start_mono_ns else mono_ns - self.rec_start_mono_ns
            elapsed = self._seg_base_ns + (ts - self._seg_t0_ticks) * (1e9 / self.tick_hz)
        else:
            elapsed = mono_ns - self.rec_start_mono_ns
        if elapsed + self.period_ns >= self.duration_ns - 1.0:      # 1 ns: float rounding only
            self.request_stop("schedule" if self.cfg.schedule else "duration_reached", at_once=True)

    def _check_fixed_params(self, exposure: float | None, gain: float | None) -> None:
        ref = self._ref_params
        if ref is None:
            return
        changed = []
        if exposure is not None and ref[0] is not None and abs(exposure - ref[0]) > max(1.0, 0.01 * ref[0]):
            changed.append(f"exposure {ref[0]:g} -> {exposure:g} us")
        if gain is not None and ref[1] is not None and abs(gain - ref[1]) > 0.05:
            changed.append(f"gain {ref[1]:g} -> {gain:g} dB")
        with self.stats_lock:
            self.stats.last_exposure_us, self.stats.last_gain_db = exposure, gain
            if changed:
                self.stats.param_changes += 1
        if changed:
            self._ref_params = (exposure, gain)
            RL.log("param", logging.ERROR, f"{self.serial}: camera parameters changed: {', '.join(changed)}", 10)
            self._queue_event("param_change", ", ".join(changed))

    def _check_continuity(self, block_id, frame_id, ts) -> None:
        """Frames missing between two received frames (v5.4). FrameID is assigned when a frame is acquired,
        BlockID when it is sent: a FrameID jump with continuous BlockIDs = dropped inside the camera (the PC
        did not read fast enough); a BlockID jump = lost on the link. Without FrameID, the camera timestamp."""
        block_gap = 0
        if block_id is not None and self.last_block_id is not None:
            block_gap = max(0, block_id - self.last_block_id - 1)
        period = 1.0 / max(self.fps, 0.1)
        dt = None
        if ts is not None and self.last_ts is not None and self.tick_hz:
            dt = (ts - self.last_ts) / self.tick_hz
        if frame_id is not None and self.last_frame_id is not None:
            d = frame_id - self.last_frame_id - 1
            if d < 0:
                RL.log("fid_back", logging.WARNING, f"{self.serial}: FrameID went backwards "
                                                    f"{self.last_frame_id} -> {frame_id} (counter reset)", 5)
            missing = max(0, d - self.failed_since_good)
        elif dt is not None:
            missing = max(0, int(round(dt / period)) - 1 - self.failed_since_good)
        else:
            missing = max(0, block_gap - self.failed_since_good)
        if missing > 0:
            inside = block_gap == 0
            with self.stats_lock:
                self.stats.gaps += missing
                if inside:
                    self.stats.camera_drops += missing
                else:
                    self.stats.transport_drops += missing
            where = "camera" if inside else "transport"
            RL.log("gap", logging.ERROR, f"{self.serial}: FRAMES LOST: {missing} ({where}). FrameID "
                                         f"{self.last_frame_id}->{frame_id}, BlockID {self.last_block_id}->{block_id}", 1)
            self._queue_event("frame_gap", f"{where}: FrameID {self.last_frame_id}->{frame_id} "
                                           f"BlockID {self.last_block_id}->{block_id}", missing)
        if block_id is not None:
            self.last_block_id = block_id
        if frame_id is not None:
            self.last_frame_id = frame_id
        if ts is not None:
            self.last_ts = ts
        self.failed_since_good = 0

    # ------------------------------------------------------------------ disconnect / reconnect

    def _acquisition_lost(self, reason: str) -> None:
        with self.stats_lock:
            self.stats.disconnects += 1
        log.error(f"{self.serial}: ACQUISITION LOST: {reason}")
        self.controller.post_event("camera_lost", serial=self.serial, reason=reason, severity="ERROR")
        self._outage_from_ns = self.last_capture_mono_ns or host_ns()
        with self.record_lock:
            if self.rs.accepting:
                self.rs.q.put(SegmentBreak(reason))
        try:
            self.handle.stop()
        except Exception:  # noqa: BLE001
            pass

    def _reconnect(self) -> bool:
        attempt = 0
        t0 = time.monotonic()
        while not self.stop_requested.is_set():
            attempt += 1
            try:
                applied = self.handle.reopen()
                _x, _y, w, h = (int(v) for v in applied.values["roi"])
                if (h, w) != self.rs.shape:
                    log.critical(f"{self.serial}: frame size after reconnect differs; stopping (data kept).")
                    self.request_stop("camera_lost", "frame size changed after reconnect")
                    return False
                self.handle.enable_metadata(set(self.metadata))
                self._removed.clear()
                self.handle.start(self.buffers_bytes)
                self._xport_last = {}                    # the driver's counters restart with start()
                outage = time.monotonic() - t0
                with self.stats_lock:
                    self.stats.reconnects += 1
                log.warning(f"{self.serial}: CAMERA RECONNECTED after {outage:.1f} s ({attempt} attempt(s)); "
                            "recording continues in a new chunk.")
                self._queue_event("reconnected", f"outage {outage:.1f}s, {attempt} attempt(s)")
                return True
            except Exception as exc:  # noqa: BLE001
                RL.log("reconnect", logging.WARNING, f"{self.serial}: reconnect attempt {attempt} failed: {exc}", 10)
                if self.stop_requested.wait(C.RECONNECT_INTERVAL_S):
                    return False
        return False

    # ------------------------------------------------------------------ monitor and finish

    def _monitor(self) -> None:
        """Host-clock backup for a fixed duration (e.g. while the camera is lost) and the disk-reserve stop."""
        next_disk = 0.0
        while not self.stop_requested.wait(0.2):
            now = time.monotonic()
            if self.duration_ns and self.rec_start_mono_ns is not None:
                grace = max(2e9, 10 * self.period_ns)
                if host_ns() - self.rec_start_mono_ns >= self.duration_ns + grace:
                    # A buffered camera is told to take no more; its frames up to the end may still be on the way.
                    self.request_stop("schedule" if self.cfg.schedule else "duration_reached",
                                      "host clock (camera not delivering frames)")
                    if not self.buffered:
                        break
            if now >= next_disk:
                next_disk = now + 1.0
                try:
                    free = free_bytes(self.root, self.env)
                except OSError:
                    continue
                if free < C.DISK_RESERVE_BYTES:
                    log.critical(f"{self.serial}: free disk space {free / 1e9:.2f} GB reached the reserve "
                                 f"({C.DISK_RESERVE_BYTES / 1e9:.1f} GB); stopping cleanly.")
                    self.request_stop("disk_reserve", f"{free} bytes free")
                    break

    def _finisher(self) -> None:
        enc = self.controller.encoder
        results = []
        try:
            self.stop_requested.wait()
            for part in self.parts:
                part.finished.wait()
            if self.cfg.rotate_every != "off":
                self.parts[0].pool.free_memory()
            ram_budget.release(self._ram_key)          # the writer is done with the pool
            self.state = "encoding"
            for part in self.parts:
                while True:
                    summary = read_json(part.root / "recording_summary.json") or {}
                    if (summary.get("joined") or {}).get("verified"):
                        break
                    if not enc.busy_with(part.root):
                        time.sleep(0.5)
                        if not enc.busy_with(part.root):
                            break
                    time.sleep(0.2)
                summary = finalize_summary(part.root) or {}
                if not (summary.get("joined") or {}).get("verified"):
                    log.error(f"{self.serial}: {part.root.name} was not joined/verified; the verified chunks and any "
                              "RAW are kept (run `camrec recover`).")
                results.append(RecordingResult(path=part.root, summary=summary,
                                               stop_reason=summary.get("stop_reason") or "error"))
        except Exception:  # noqa: BLE001
            self.error = traceback.format_exc()
            log.critical(f"{self.serial}: finishing the recording failed:\n{self.error}")
            for part in self.parts[len(results):]:
                summary = read_json(part.root / "recording_summary.json") or {}
                results.append(RecordingResult(path=part.root, summary=summary, stop_reason="error"))
        finally:
            ram_budget.release(self._ram_key)
            for part in self.parts:
                enc.detach(part.root)
            if self._awake is not None:
                self._awake.release()
            if self._log_handler is not None:
                log.removeHandler(self._log_handler)
        self.results = results
        self.result = results[-1] if results else None
        self.state = "finished"
        self.session.recording_finished(self)
        self.done.set()

    def wait(self, timeout: float | None = None) -> RecordingResult:
        if not self.done.wait(timeout):
            raise TimeoutError(f"camera {self.serial}: recording not finished within {timeout} s")
        if self.result is None:
            raise CamrecError(f"camera {self.serial}: the recording failed to start: {self.error}")
        self.controller.flush_alerts()
        return self.result

    def encoder_should_pause(self) -> bool:
        """v5.4 hysteresis on the RAM pool: the encoder steps aside while the RAW writer is behind."""
        rs = self.rs
        if rs is None or rs.finished.is_set():
            return False
        if rs.writer_state != "ok":
            return True
        f = rs.pool.fill_fraction()
        paused = getattr(self, "_enc_paused", False)
        if paused and f <= C.ENCODER_RESUME_POOL_FRACTION:
            paused = False
        elif not paused and f >= C.ENCODER_SUSPEND_POOL_FRACTION:
            paused = True
        self._enc_paused = paused
        return paused

    # ------------------------------------------------------------------ summary

    def _summary_fields(self, summary: dict, part: RecordingSession | None = None) -> dict:
        """The Controller's part of recording_summary.json, merged in by the writer when it finishes."""
        with self.stats_lock:
            end_stats = dict(getattr(part, "_acq_end", self.stats.__dict__))
        start_stats = getattr(part, "_acq_start", {})
        st = AcqStats(**end_stats)
        for name in ("camera_drops", "transport_drops", "grab_failures", "missed_triggers"):
            setattr(st, name, getattr(st, name) - int(start_stats.get(name, 0)))
        outage = (getattr(part, "_outage_end", self.outage_missing) -
                  getattr(part, "_outage_start", 0))
        losses = empty_losses()
        losses["camera"] = st.camera_drops
        losses["transport"] = st.transport_drops + st.grab_failures + outage
        losses["disk_full"] = int(summary.get("frames_lost_unwritable") or 0)
        losses["missed_trigger"] = st.missed_triggers
        m = self.metadata
        ran, not_run = [], {}
        if base.MetaField.FRAME_ID in m:
            ran.append("frame_id_continuity")
        elif base.MetaField.TIMESTAMP in m:
            ran.append("timestamp_continuity")
            not_run["frame_id_continuity"] = "the camera sends no FrameID"
        else:
            not_run["frame_id_continuity"] = "the camera sends neither FrameID nor a timestamp"
        if base.MetaField.TIMESTAMP in m:
            ran.append("camera_timestamp")
        else:
            not_run["camera_timestamp"] = "the camera sends no timestamp"
        if base.MetaField.CRC in m:
            ran.append("payload_crc")
        else:
            not_run["payload_crc"] = "the camera sends no CRC"
        if base.MetaField.EXPOSURE in m or base.MetaField.GAIN in m:
            ran.append("fixed_exposure_gain")
        else:
            not_run["fixed_exposure_gain"] = "the camera sends no exposure/gain chunks"
        if self.cfg.clock == "free-run":
            not_run["camera_trigger_counter"] = "free-run recording (no trigger input)"
            not_run["counter_value_chunk"] = "free-run recording (no trigger counter)"
        elif base.MetaField.COUNTER in m:
            ran.extend(("camera_trigger_counter", "counter_value_chunk"))
        else:
            not_run["camera_trigger_counter"] = "camera has no qualified trigger counter"
            not_run["counter_value_chunk"] = "camera sends no CounterValue chunk"
        eb = self.encoder_binding
        return {
            "app_version": __version__,
            "camera": {"vendor": self.info.vendor, "model": self.info.model, "serial": self.info.serial},
            "pixel": {"pfnc": self.pixel.name, "significant_bits": self.pixel.significant_bits,
                      "ffmpeg_pix_fmt": self.pixel.ffmpeg_pix_fmt, "cfa_pattern": self.pixel.cfa_pattern},
            "verification": {"psnr_peak": self.pixel.psnr_peak},
            "subject_id": self.cam.subject_id,
            "descriptor": descriptors.summary_fields(self.descriptor),
            "duration": self._duration_dict(),
            "stop_reason": (part.stop_reason if part is not None else self.stop_reason) or "error",
            "frames": {"recorded": int(summary.get("frames_recorded") or 0), "missing": sum(losses.values()),
                       "armed_discarded": self.armed_discarded if part is self.parts[0] else 0,
                       "lost_by_cause": losses},
            "timing": {"nominal_fps": self.fps, "measured_fps": None, "cfr_ok": False},
            "audits": {"ran": ran, "not_run": not_run},
            "joined": {"path": None, "verified": False, "mixed_encoders": False},
            "encoder": {"name": eb["encoder"], "preset": eb["preset"], "crf": eb["crf"],
                        "ffmpeg_version": eb["ffmpeg_version"]},
            "ram_pool": {"bytes": self.ram_pool["bytes"], "lock": self.ram_pool["lock"]},
            "acquisition": {k: (v - start_stats.get(k, 0) if isinstance(v, (int, float)) and
                             not k.startswith("last_") and k != "pool_wait_max_s" else v)
                            for k, v in end_stats.items()},
            "outage_frames_estimated": outage,
            **({"schedule": {"missed_start": False, **self.cfg.schedule}} if self.cfg.schedule else {}),
        }

    def snapshot(self) -> dict[str, Any]:
        with self.stats_lock:
            st = dict(self.stats.__dict__)
        rec = self.rs.snapshot().__dict__ if self.rs is not None else {}
        flow = self.flow()
        return {"serial": self.serial, "state": self.state, "root": str(self.root) if self.root else None,
                "acquisition": st, "writer": dict(rec),
                "flow": {"state": flow.state, "pending": flow.pending, "link_down_s": flow.link_down_s,
                         "buffer_fill": flow.buffer_fill}}
