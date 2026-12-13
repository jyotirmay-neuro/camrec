"""Qualification batteries (design §6, L3).

Record scope, R1–R8: what a camera must pass before it records without a banner. Each test is "pass", "fail",
"n/a" (cannot apply to this camera or rig, with the reason in `details`) or "not run" (needs the user, e.g.
unplugging the camera, and no prompt was given). The level is L3 only when every test is "pass" or "n/a".

On a fake rig (`CAMREC_FAKE_RIG`) the physical steps are injected through the rig's control channel: R7 unplugs
the camera, R8 stalls the host. On real hardware R7 asks the user (the `prompt` callback) and R8 sleeps.
The sync battery S1–S6 arrives with Phase 1 Task 13.
"""

from __future__ import annotations

import shutil
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from camrec.drivers import base, get_driver
from camrec.errors import CamrecError
from camrec.models.probe import find_device, full_env, match_device, probe

RECORD_TESTS = tuple(f"R{i}" for i in range(1, 9))
R3_SECONDS = 120.0
R3_FPS_FRACTION = 0.9
R5_PPM = 500.0
R5_MIN_SECONDS = 60.0
R8_STALL_S = 3.0
REOPEN_WAIT_S = 15.0
EXPOSURE_CAP_US = 1_000_000.0


@dataclass
class Qualification:
    serial: str
    scope: str
    descriptor_id: str
    tests: dict[str, str] = field(default_factory=dict)
    details: dict[str, str] = field(default_factory=dict)
    measured: dict[str, Any] = field(default_factory=dict)
    roles: set[str] = field(default_factory=set)
    level: str = "L1"

    @property
    def passed(self) -> bool:
        return bool(self.tests) and all(v in ("pass", "n/a") for v in self.tests.values())

    def record(self, firmware: str = "") -> dict[str, Any]:
        """The descriptor's `qualification.<scope>` table for this run."""
        from camrec import __version__
        return {"level": self.level, "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                "app_version": __version__, "serial": self.serial, "firmware": firmware,
                "tests": dict(self.tests)}

    def to_dict(self) -> dict[str, Any]:
        return {"serial": self.serial, "scope": self.scope, "descriptor": self.descriptor_id, "level": self.level,
                "tests": self.tests, "details": self.details, "measured": self.measured, "roles": sorted(self.roles)}


def unwrap_ticks(values: list[int], bits: int) -> list[int]:
    """Make a wrapping `bits`-wide tick counter monotonic (each step < half the range)."""
    if bits >= 64 or not values:
        return list(values)
    span = 1 << bits
    out, offset, prev = [], 0, values[0]
    for v in values:
        if v < prev and prev - v > span // 2:
            offset += span
        out.append(v + offset)
        prev = v
    return out


def _wrap_logic_ok() -> bool:
    raw = [(1_000 + i * 600_000_000) % (1 << 32) for i in range(40)]
    un = unwrap_ticks(raw, 32)
    return all(b - a == 600_000_000 for a, b in zip(un, un[1:], strict=False))


# ---------------------------------------------------------------------------- grabbing helpers

@dataclass
class Grab:
    metas: list[base.FrameMeta] = field(default_factory=list)
    timeouts: int = 0
    failed: int = 0
    host_first: float | None = None
    host_last: float | None = None


def _grab(handle, frames: int | None = None, seconds: float | None = None, camera_seconds: float | None = None,
          timeout_s: float = 2.0, max_timeouts: int = 3) -> Grab:
    g = Grab()
    t_end = None if seconds is None else time.monotonic() + seconds
    while True:
        if frames is not None and len(g.metas) >= frames:
            break
        if t_end is not None and time.monotonic() >= t_end:
            break
        if camera_seconds is not None and len(g.metas) >= 2:
            m0, m1 = g.metas[0], g.metas[-1]
            if m0.tick_hz and (m1.camera_ts_ticks - m0.camera_ts_ticks) / m0.tick_hz >= camera_seconds:
                break
        r = handle.retrieve(timeout_s)
        if isinstance(r, base.Frame):
            now = time.monotonic()
            g.host_first = now if g.host_first is None else g.host_first
            g.host_last = now
            g.metas.append(r.meta)
            r.release()
        elif isinstance(r, base.GrabFailed):
            g.failed += 1
        else:
            g.timeouts += 1
            if g.timeouts >= max_timeouts:
                break
    return g


def _gaps(metas: list[base.FrameMeta], attr: str) -> int:
    vals = [getattr(m, attr) for m in metas if getattr(m, attr) is not None]
    return sum(max(0, b - a - 1) for a, b in zip(vals, vals[1:], strict=False))


def _reopen(handle, wait_s: float = REOPEN_WAIT_S) -> base.Applied:
    t_end = time.monotonic() + wait_s
    while True:
        try:
            return handle.reopen()
        except base.DriverError:
            if time.monotonic() >= t_end:
                raise
            time.sleep(0.2)


# ---------------------------------------------------------------------------- the record battery

class _Record:
    def __init__(self, q: Qualification, handle, info: base.DeviceInfo, descriptor, env: Mapping[str, str],
                 prompt: Callable[[str], None] | None, duration_s: float):
        self.q, self.h, self.info, self.d, self.env = q, handle, info, descriptor, env
        self.prompt, self.duration_s = prompt, duration_s
        from camrec.testing.rig import FakeRig
        self.rig = FakeRig.from_env(env) if env.get("CAMREC_FAKE_RIG") else None
        self.caps: base.Capabilities = handle.caps
        self.frame_bytes = max(1, self.caps.width_max * self.caps.height_max)
        self.r3_grab: Grab | None = None
        self.fps = 0.0

    def set(self, test: str, result: str, detail: str = "") -> None:
        self.q.tests[test] = result
        if detail:
            self.q.details[test] = detail

    def run(self, test: str, fn) -> None:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - a test that raises fails, with the reason
            self.set(test, "fail", f"{type(exc).__name__}: {exc}")
            try:
                self.h.stop()
            except Exception:  # noqa: BLE001
                pass

    def safe_exposure(self, fps: float) -> float:
        default = self.d.get("defaults.exposure_us")
        default = float(default) if isinstance(default, (int, float)) else 10_000.0
        lo = self.caps.exposure_us_range[0] if self.caps.exposure_us_range else 0.0
        return max(lo, min(default, 0.5e6 / max(fps, 1.0)))

    # R1: apply and read back
    def r1(self) -> None:
        problems = []
        points = []
        if self.caps.exposure_us_range:
            lo, hi = self.caps.exposure_us_range
            points += [base.ImageSettings(exposure_us=lo, fps=0.5),
                       base.ImageSettings(exposure_us=min(hi, EXPOSURE_CAP_US), fps=0.5)]
        if self.caps.gain_db_range:
            lo, hi = self.caps.gain_db_range
            points.append(base.ImageSettings(gain_db=round((lo + hi) / 2, 2)))
        for s in points:
            applied = self.h.apply(s)
            problems += applied.warnings
        coerce = {int(k): int(v) for k, v in (self.d.get("binning.coerce") or {}).items()}
        for b in self.caps.binning_factors:
            applied = self.h.apply(base.ImageSettings(binning=(b, b)))
            ok = {(b, b)} | ({(coerce[b], coerce[b])} if b in coerce else set())    # design §4: coerce exempts
            if tuple(applied.values.get("binning", ())) not in ok:
                problems.append(f"binning {b}: read back {applied.values.get('binning')}")
        for fmt in ("Mono8",):
            applied = self.h.apply(base.ImageSettings(pixel_format=fmt))
            if applied.values.get("pixel_format") != fmt:
                problems.append(f"pixel format {fmt}: read back {applied.values.get('pixel_format')}")
        self.h.apply(base.ImageSettings(exposure_us=self.safe_exposure(30.0), gain_db=0.0))
        self.set("R1", "fail" if problems else "pass", "; ".join(problems))

    # R2: fixed settings lock, no unhandled auto node
    def r2(self, unhandled: list[str]) -> None:
        violations = self.h.lock_fixed()
        problems = [f"lock_fixed: {v}" for v in violations] + [f"unhandled auto node {n}" for n in unhandled]
        self.set("R2", "fail" if problems else "pass", "; ".join(problems))

    # R3: free run at 90 % of the resulting maximum
    def r3(self) -> None:
        ask = self.caps.fps_max or 1000.0
        applied = self.h.apply(base.ImageSettings(fps=ask, exposure_us=self.safe_exposure(ask)))
        resulting = float(applied.values.get("fps") or ask)
        declared = self.d.get("controls.frame_rate.max_full_mono8")
        if isinstance(declared, (int, float)) and declared > 0:
            resulting = min(resulting, float(declared))
        self.fps = round(resulting * R3_FPS_FRACTION, 3)
        self.h.apply(base.ImageSettings(fps=self.fps, exposure_us=self.safe_exposure(self.fps)))
        self.h.enable_metadata(set(base.MetaField))
        self.h.start(self.frame_bytes * 256)
        try:
            if self.caps.tick_hz and getattr(self.h, "simulated_clock", False):
                g = _grab(self.h, camera_seconds=self.duration_s)
            else:
                g = _grab(self.h, seconds=self.duration_s)
            stats = self.h.stats()
        finally:
            self.h.stop()
        self.r3_grab = g
        gaps = _gaps(g.metas, "frame_id") or _gaps(g.metas, "block_id")
        lost = sum(v or 0 for v in (stats.failed_buffers, stats.missed, stats.camera_dropped))
        self.q.measured["R3"] = {"fps": self.fps, "frames": len(g.metas), "frame_id_gaps": gaps,
                                 "transport_loss": lost, "grab_failed": g.failed, "timeouts": g.timeouts}
        ok = g.metas and gaps == 0 and lost == 0 and g.failed == 0 and g.timeouts == 0
        self.set("R3", "pass" if ok else "fail",
                 f"{len(g.metas)} frames at {self.fps} fps, {gaps} frame_id gaps, {lost} transport loss, "
                 f"{g.failed} failed, {g.timeouts} timeouts")

    # R5: tick rate against the host clock (from the R3 run), and the wrap logic
    def r5(self) -> None:
        if not _wrap_logic_ok():
            self.set("R5", "fail", "timestamp wrap logic failed on synthetic data")
            return
        if getattr(self.h, "simulated_clock", False):
            self.set("R5", "n/a", "simulated camera clock (fake rig): tick rate not measurable; wrap logic ok")
            return
        g, tick = self.r3_grab, self.caps.tick_hz
        if not tick:
            self.set("R5", "n/a", "the camera reports no timestamp tick rate")
            return
        if g is None or len(g.metas) < 2 or g.host_first is None:
            self.set("R5", "fail", "no R3 frames to measure the tick rate on")
            return
        host = g.host_last - g.host_first
        if host < min(R5_MIN_SECONDS, self.duration_s * 0.9):
            self.set("R5", "fail", f"only {host:.1f} s of frames (needs {R5_MIN_SECONDS:.0f} s)")
            return
        ticks = g.metas[-1].camera_ts_ticks - g.metas[0].camera_ts_ticks
        ppm = (ticks / host / tick - 1) * 1e6
        self.q.measured["R5"] = {"tick_hz": ticks / host, "ppm": round(ppm, 1)}
        self.set("R5", "pass" if abs(ppm) <= R5_PPM else "fail", f"tick rate {ppm:+.0f} ppm vs declared {tick:g} Hz")

    # R6: 10 x stop/start, 2 x reopen
    def r6(self) -> None:
        problems = []
        for i in range(10):
            self.h.start(self.frame_bytes * 64)
            g = _grab(self.h, frames=3)
            self.h.stop()
            if len(g.metas) < 3:
                problems.append(f"start {i + 1}: {len(g.metas)} frames")
        for i in range(2):
            self.h.start(self.frame_bytes * 64)
            before = _grab(self.h, frames=3).metas
            self.h.stop()
            _reopen(self.h)
            self.h.start(self.frame_bytes * 64)
            after = _grab(self.h, frames=3).metas
            self.h.stop()
            if not before or not after:
                problems.append(f"reopen {i + 1}: no frames")
                continue
            if after[0].segment != before[-1].segment + 1:
                problems.append(f"reopen {i + 1}: segment {before[-1].segment} -> {after[0].segment}")
            went_back = (after[0].camera_ts_ticks is not None and before[-1].camera_ts_ticks is not None
                         and after[0].camera_ts_ticks < before[-1].camera_ts_ticks)
            if went_back != bool(after[0].tick_reset):
                problems.append(f"reopen {i + 1}: tick_reset={after[0].tick_reset} but the clock "
                                f"{'went back' if went_back else 'continued'}")
        self.set("R6", "fail" if problems else "pass", "; ".join(problems))

    # R7: unplug, detect, reconnect
    def r7(self) -> None:
        if self.rig is None and self.prompt is None:
            self.set("R7", "not run", "needs the user to unplug the camera (run `camrec models qualify` "
                                      "interactively)")
            return
        removed = []
        self.h.on_removed(lambda: removed.append(time.monotonic()))
        self.h.start(self.frame_bytes * 64)
        before = _grab(self.h, frames=3).metas
        if self.rig is not None:
            self.rig.inject(self.info.serial, "disconnect", for_s=0.5)
        else:
            self.prompt(f"Unplug camera {self.info.serial} now (within 60 s), then plug it back in when asked.")
        lost = False
        t_end = time.monotonic() + (10.0 if self.rig is not None else 60.0)
        while time.monotonic() < t_end and not lost:
            try:
                r = self.h.retrieve(0.5)
                if isinstance(r, base.Frame):
                    r.release()
            except base.DeviceLost:
                lost = True
            lost = lost or bool(removed)
        if not lost:
            self.h.stop()
            self.set("R7", "fail", "the removal was not detected")
            return
        if self.rig is None:
            self.prompt(f"Plug camera {self.info.serial} back in.")
        _reopen(self.h, REOPEN_WAIT_S if self.rig is not None else 60.0)
        self.h.start(self.frame_bytes * 64)
        after = _grab(self.h, frames=3).metas
        self.h.stop()
        problems = []
        if not after:
            problems.append("no frames after the reconnect")
        elif before and after[0].segment != before[-1].segment + 1:
            problems.append(f"segment {before[-1].segment} -> {after[0].segment}")
        elif before and after[0].camera_ts_ticks is not None and before[-1].camera_ts_ticks is not None \
                and after[0].camera_ts_ticks < before[-1].camera_ts_ticks and not after[0].tick_reset:
            problems.append("the camera clock restarted but tick_reset was not set")
        self.set("R7", "fail" if problems else "pass", "; ".join(problems) or "removal detected, reconnected")

    # R8: host stall
    def r8(self) -> None:
        fps = self.fps or 30.0
        self.h.apply(base.ImageSettings(fps=fps, exposure_us=self.safe_exposure(fps)))
        self.h.start(self.frame_bytes * 16)
        try:
            pre = _grab(self.h, frames=5).metas
            if self.rig is not None:
                self.rig.inject(self.info.serial, "host_stall", for_s=R8_STALL_S)
            else:
                time.sleep(R8_STALL_S)
            post = _grab(self.h, frames=int(fps * R8_STALL_S) + 20).metas
            stats = self.h.stats()
        finally:
            self.h.stop()
        metas = pre + post
        fid_gaps, blk_gaps = _gaps(metas, "frame_id"), _gaps(metas, "block_id")
        transport = sum(v or 0 for v in (stats.failed_buffers, stats.missed))
        if not (fid_gaps or blk_gaps or transport or stats.camera_dropped):
            self.set("R8", "fail", f"a {R8_STALL_S:.0f} s host stall lost no frame: loss not detectable "
                                   "(buffers larger than the stall?)")
            return
        measured = "yes" if fid_gaps and not blk_gaps else "no"
        declared = self.d.get("metadata.frame_id_counts_internal_drops") or "unknown"
        self.q.measured["R8"] = {"frame_id_gaps": fid_gaps, "block_id_gaps": blk_gaps, "transport_loss": transport,
                                 "camera_dropped": stats.camera_dropped,
                                 "frame_id_counts_internal_drops": measured}
        if declared not in ("unknown", measured):
            self.set("R8", "fail", f"frame_id_counts_internal_drops measured {measured}, declared {declared}")
        else:
            self.set("R8", "pass", f"loss detected ({fid_gaps} frame_id gaps, {blk_gaps} block_id gaps); "
                                   f"frame_id_counts_internal_drops = {measured}")


def _r4(q: Qualification, info: base.DeviceInfo, env: Mapping[str, str]) -> None:
    """R4: a short recording through the Controller: encode, verify, MD5 round trip (Mono8)."""
    from camrec.controller import Controller
    out = tempfile.mkdtemp(prefix="camrec-qualify-")
    ctl = Controller(output_dir=out, env=dict(env))
    try:
        cam = ctl.open_session(vendor=info.vendor).add_camera(info.serial, subject_id="qualify")
        cam.configure(duration="00:00:02", codec="FFV1")
        cam.start()
        s = cam.wait_finished(timeout=300).summary
        ok = bool(s.get("joined", {}).get("verified"))
        q.tests["R4"] = "pass" if ok else "fail"
        q.details["R4"] = "encoded, verified, MD5 round trip" if ok else f"joined: {s.get('joined')}"
    except Exception as exc:  # noqa: BLE001
        q.tests["R4"] = "fail"
        q.details["R4"] = f"{type(exc).__name__}: {exc}"
    finally:
        ctl.close()
        shutil.rmtree(out, ignore_errors=True)


def qualify(serial: str, scope: str = "record", env: Mapping[str, str] | None = None, *, library=None,
            duration_s: float = R3_SECONDS, prompt: Callable[[str], None] | None = None,
            sync_device: str | None = None, roles=None) -> Qualification:
    if scope == "sync":
        return _qualify_sync(serial, full_env(env), library, sync_device, roles)
    if scope != "record":
        raise CamrecError(f"unknown qualification scope {scope!r} (record or sync)")
    env = full_env(env)
    info = find_device(serial, env)
    m = match_device(info, library)
    pr = probe(serial, env, active=False, library=library)
    unhandled = sorted(set(pr.fields.get("processing.auto_nodes") or []) -
                       {a.get("node") for a in (m.descriptor.get("processing.autos_off") or [])})
    q = Qualification(serial, scope, m.descriptor.id)
    handle = get_driver(info.vendor, env).open(serial)
    try:
        r = _Record(q, handle, info, m.descriptor, env, prompt, duration_s)
        r.run("R1", r.r1)
        r.run("R2", lambda: r.r2(unhandled))
        r.run("R3", r.r3)
        r.run("R5", r.r5)
        r.run("R6", r.r6)
        r.run("R7", r.r7)
        r.run("R8", r.r8)
    finally:
        handle.close()
    _r4(q, info, env)
    q.tests = {t: q.tests.get(t, "not run") for t in RECORD_TESTS}
    q.level = "L3" if q.passed else ("L2" if not pr.conflicts else "L1")
    return q


def _qualify_sync(serial: str, env: Mapping[str, str], library, sync_device: str | None,
                  roles) -> Qualification:
    """S1–S6 on the synthetic rig. Physical L3 still needs bench evidence."""
    from camrec.testing.sync_sim import find as find_simulated

    info = find_device(serial, env)
    match = match_device(info, library)
    q = Qualification(serial, "sync", match.descriptor.id, roles=set(roles or ()))
    dev = find_simulated(sync_device or "")
    if dev is None or serial not in dev.wires:
        q.tests = {t: "not run" for t in ("S1", "S2", "S3")}
        q.details["S1"] = "a wired SyncLink test device is required"
        return q
    trigger, feedback = dev.wires[serial]
    handle = get_driver(info.vendor, env).open(serial)
    try:
        hello = dev.hello()
        if hello["protocol_major"] != 1:
            q.tests = {t: "fail" for t in ("S1", "S2", "S3")}
            q.details["S1"] = "SyncLink major version mismatch"
            return q
        dev.configure(30.0)
        handle.lock_fixed()
        handle.apply(base.ImageSettings(fps=30.0, exposure_us=1000.0))
        io_roles = {"trigger_in": trigger, "exposure_out": feedback}
        ttl_line = dev.ttl_lines.get(serial) if "ttl_in" in q.roles else None
        if ttl_line:
            io_roles["ttl_in"] = ttl_line
            dev.rig.schedule_line_toggles(serial, ttl_line, [5, 10])
        handle.configure_io(base.IoConfig(roles=io_roles, clock="external"))
        have = handle.enable_metadata({base.MetaField.COUNTER, base.MetaField.FRAME_ID,
                                       base.MetaField.TIMESTAMP, base.MetaField.LINE_STATUS})
        q.tests["S3"] = "pass" if handle.raw_node("LineSource").value == "ExposureActive" else "fail"
        q.details["S3"] = "simulated exposure output configured and read back; physical feedback needs bench evidence"
        dev.arm()
        handle.start(handle.caps.width_max * handle.caps.height_max * 32)
        dev.run(30.0, 2.0)
        first = _grab(handle, frames=60, timeout_s=0.3, max_timeouts=2)
        handle.stop()
        dev.stop()
        counts = [m.trigger_counter for m in first.metas]
        q.tests["S1"] = "pass" if base.MetaField.COUNTER in have and counts == list(range(60)) else "fail"
        q.details["S1"] = f"{len(counts)} camera counter values for 60 simulated pulses"
        dev.faults["missing_pulses"] = [2, 3]
        dev.arm()
        handle.start(handle.caps.width_max * handle.caps.height_max * 32)
        dev.run(30.0, 1.0)
        second = _grab(handle, frames=28, timeout_s=0.3, max_timeouts=2)
        handle.stop()
        dev.stop()
        counters = [m.trigger_counter for m in second.metas]
        gaps = sum(max(0, b - a - 1) for a, b in zip(counters, counters[1:], strict=False))
        q.tests["S2"] = "pass" if gaps == 2 else "fail"
        q.details["S2"] = f"counter detected {gaps} missing simulated trigger pulses"
        if ttl_line:
            bit = 1 << max(0, int(ttl_line.removeprefix("Line")) - 1)
            states = [bool((m.line_status or 0) & bit) for m in first.metas]
            q.tests["S4"] = ("pass" if base.MetaField.LINE_STATUS in have and
                             states[:5] == [False] * 5 and states[5:10] == [True] * 5 and
                             states[10:15] == [False] * 5 else "fail")
            q.details["S4"] = "TTL line transitions are present at the expected frame latches"
            indices = [m.trigger_counter for m in first.metas]
            q.tests["S5"] = "pass" if indices[5] == 5 and indices[10] == 10 else "fail"
            q.details["S5"] = "TTL transitions align with SyncLink pulse indices"
            ticks = [m.camera_ts_ticks for m in first.metas]
            expected_tick = handle.caps.tick_hz / 30.0 if handle.caps.tick_hz else None
            intervals = [b - a for a, b in zip(ticks, ticks[1:], strict=False)] if all(t is not None for t in ticks) else []
            q.tests["S6"] = ("pass" if expected_tick and intervals and
                             max(abs(delta - expected_tick) for delta in intervals) <= 1 else "fail")
            q.details["S6"] = "camera timestamps follow the known pulse clock within one tick"
    except Exception as exc:  # noqa: BLE001 - qualification must report the failed bench step
        for test in (("S1", "S2", "S3", "S4", "S5", "S6") if "ttl_in" in q.roles else ("S1", "S2", "S3")):
            q.tests.setdefault(test, "fail")
        q.details["S1"] = f"{type(exc).__name__}: {exc}"
    finally:
        handle.close()
        dev.faults.pop("missing_pulses", None)
    q.level = "L3" if q.passed else "L1"
    return q
