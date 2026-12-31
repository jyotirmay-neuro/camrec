"""The capacity planner: "can this PC record this?" (plan §7.3).

`plan(cameras, output_dir, duration, codec, machine=None) -> CapacityPlan`. Every verdict is a logged,
overridable warning, except three hard refusals, each because loss would be certain:

- (a) the free disk (after the reserve) cannot hold one minimal chunk plus its encoded copy and the RAW backlog;
- (b) the free RAM is below the minimal single-camera pool;
- (c) fixed duration only: the disk cannot hold the whole recording plus the RAW backlog. A free run is never
  refused under (c): its disk verdict shows the time until the disk reserve, where it stops cleanly (§7.7).

Cameras are dicts {serial, width, height, fps, bytes_per_pixel[, codec][, duration]}; `codec` is a codec
(FFV1, H264, H265) or an encoder name (a GPU encoder such as h264_nvenc, or the test rig's "fakegpu").
`MachineProfile.encoder_fps` / `verify_fps` are frames per second this PC encodes / verifies, keyed by codec or
encoder, at each camera's own geometry (or at `fps_pixels` pixels per frame, scaled, when that is set).
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from camrec.core import config as C

USB_CONTROLLER_BYTES_S = 380e6          # ~ one USB3 Gen1 host controller
USB_TIGHT = 0.80
USB_ONE_CAMERA_WARN = 0.70
DISK_TIGHT = 0.70
ENCODER_MARGIN = 1.25                   # capacity / need below this is "tight"
MIN_CHUNK_S = 30.0                      # rule (a): the shortest stretch the recorder must be able to hold
ACQ_CORES_PER_CAMERA = 0.25             # acquisition copy + MD5 + RAW writer
NETWORK_SHARE = 0.80                    # the rest is needed to catch up after an interruption
# size of a frame on the network / its pixels; cautious values, the real ones depend on the scene
STREAM_RATIO = {"raw": 1.0, "lossless": 0.6, "mjpeg": 0.2, "h264": 0.05}
FREE_RUN_WARN_H = 24.0
FREE_RUN_RED_H = 1.0
CODEC_OF_ENCODER = {e: codec for codec, pairs in C.GPU_ENCODERS.items() for _v, e in pairs}
CODEC_OF_ENCODER[C.FAKE_GPU_ENCODER] = "H264"


@dataclass
class MachineProfile:
    cores: int
    ram_available_bytes: int
    disk_write_bytes_s: float | None
    disk_free_bytes: int
    usb_controllers: dict[str, list[str]] = field(default_factory=dict)
    encoder_fps: dict[str, float] = field(default_factory=dict)
    verify_fps: dict[str, float] = field(default_factory=dict)
    gpu_sessions: int | None = 0
    fps_pixels: int | None = None
    measured: dict[str, str] = field(default_factory=dict)     # how each value was obtained

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Verdict:
    resource: str
    level: str                          # ok | warn | red
    message: str
    refuse: bool = False
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CapacityPlan:
    verdicts: list[Verdict]
    machine: MachineProfile
    cameras: list[dict]

    @property
    def refused(self) -> bool:
        return any(v.refuse for v in self.verdicts)

    @property
    def worst(self) -> str:
        levels = {v.level for v in self.verdicts}
        return "red" if "red" in levels else ("warn" if "warn" in levels else "ok")

    def verdict(self, resource: str) -> Verdict | None:
        return next((v for v in self.verdicts if v.resource == resource), None)

    def to_dict(self) -> dict:
        return {"refused": self.refused, "worst": self.worst, "verdicts": [v.to_dict() for v in self.verdicts],
                "machine": self.machine.to_dict()}


# ---------------------------------------------------------------------------- helpers

def codec_family(codec: str) -> str:
    return codec if codec in C.CODECS else CODEC_OF_ENCODER.get(codec, codec)


def is_gpu(codec: str) -> bool:
    return C.is_gpu_encoder(codec)


def _gb(n: float) -> str:
    return f"{n / 1e9:,.1f} GB"


def _mb_s(n: float) -> str:
    return f"{n / 1e6:,.0f} MB/s"


def _hours(h: float) -> str:
    return f"{h:,.1f} h" if h >= 1 else f"{h * 60:,.0f} min"


@dataclass
class _Cam:
    serial: str
    width: int
    height: int
    fps: float
    bpp: int
    codec: str
    duration: float | None

    @property
    def frame_bytes(self) -> int:
        return self.width * self.height * self.bpp

    @property
    def raw_bytes_s(self) -> float:
        return self.frame_bytes * self.fps

    @property
    def ratio(self) -> float:
        return float(C.CODECS[codec_family(self.codec)]["est_ratio"]) if codec_family(self.codec) in C.CODECS \
            else 0.5


def _cams(cameras: Iterable[Mapping], codec: str, duration: float | None) -> list[_Cam]:
    out = []
    for c in cameras:
        out.append(_Cam(str(c["serial"]), int(c["width"]), int(c["height"]), float(c["fps"]),
                        int(c.get("bytes_per_pixel", 1)), str(c.get("codec") or codec),
                        c.get("duration", duration)))
    return out


def _rate_at(table: Mapping[str, float], cam: _Cam, m: MachineProfile) -> float | None:
    """Frames/s of this PC for this camera's codec and geometry, or None if not measured."""
    v = table.get(cam.codec) or (table.get(codec_family(cam.codec)) if not is_gpu(cam.codec) else None)
    if not v:
        return None
    if m.fps_pixels:
        v = v * m.fps_pixels / max(1, cam.width * cam.height)
    return float(v)


def _load(table: Mapping[str, float], cams: list[_Cam], m: MachineProfile) -> tuple[float | None, list[str]]:
    """Fraction of the machine the cameras need for this stage (1.0 = exactly all of it); None if unmeasured."""
    total, missing = 0.0, []
    for c in cams:
        r = _rate_at(table, c, m)
        if r is None:
            missing.append(c.codec)
            continue
        total += c.fps / r
    return (None if missing and total == 0 else total), sorted(set(missing))


# ---------------------------------------------------------------------------- the checks

def _usb(cams: list[_Cam], m: MachineProfile) -> Verdict:
    if not m.usb_controllers:
        return Verdict("usb", "ok", "USB topology unknown on this PC: per-controller load not checked "
                                    f"(total {_mb_s(sum(c.raw_bytes_s for c in cams))}).")
    by_serial = {c.serial: c for c in cams}
    worst, lines, detail = "ok", [], {}
    for ctrl, serials in m.usb_controllers.items():
        members = [by_serial[s] for s in serials if s in by_serial]
        if not members:
            continue
        load = sum(c.raw_bytes_s for c in members)
        frac = load / USB_CONTROLLER_BYTES_S
        detail[ctrl] = {"bytes_s": load, "fraction": round(frac, 3), "cameras": [c.serial for c in members]}
        names = ", ".join(c.serial for c in members)
        if frac > 1.0:
            worst = "red"
            lines.append(f"controller {ctrl} ({names}): {_mb_s(load)} of ~{_mb_s(USB_CONTROLLER_BYTES_S)} — too much; "
                         "move a camera to another controller, or lower resolution / fps")
        elif frac > USB_TIGHT or any(c.raw_bytes_s > USB_ONE_CAMERA_WARN * USB_CONTROLLER_BYTES_S for c in members):
            worst = "warn" if worst == "ok" else worst
            lines.append(f"controller {ctrl} ({names}): {_mb_s(load)} of ~{_mb_s(USB_CONTROLLER_BYTES_S)} — tight")
        else:
            lines.append(f"controller {ctrl} ({names}): {_mb_s(load)} of ~{_mb_s(USB_CONTROLLER_BYTES_S)} — OK")
    unplaced = [c.serial for c in cams if not any(c.serial in s for s in m.usb_controllers.values())]
    if unplaced:
        lines.append(f"controller unknown for {', '.join(unplaced)}")
    return Verdict("usb", worst, "; ".join(lines), detail=detail)


def network_verdict(cameras: Iterable[Mapping]) -> Verdict | None:
    """Can the network carry what the network cameras send? None without such cameras.

    Their dicts have `network = {"stream_format", "link_bytes_s"}`. A camera's buffer hides a link that is too slow
    for a while, then frames are lost, so this has to be said before the recording."""
    worst, lines, detail = "ok", [], {}
    for c in cameras:
        net = c.get("network")
        if not net:
            continue
        fmt = str(net.get("stream_format") or "raw")
        pixels = float(c["width"]) * float(c["height"]) * int(c.get("bytes_per_pixel", 1))
        need = pixels * float(c["fps"]) * STREAM_RATIO.get(fmt, 1.0)
        link = net.get("link_bytes_s")
        detail[str(c["serial"])] = {"needed_bytes_s": need, "link_bytes_s": link, "stream_format": fmt}
        about = "" if fmt == "raw" else "about "
        if not link:
            worst = _worse(worst, "warn")
            lines.append(f"{c['serial']}: needs {about}{_mb_s(need)}; network speed not measured")
            continue
        share = need / link
        if share <= NETWORK_SHARE:
            lines.append(f"{c['serial']}: needs {about}{_mb_s(need)} of {_mb_s(link)} — OK")
            continue
        fits = link * NETWORK_SHARE / (pixels * STREAM_RATIO.get(fmt, 1.0))
        options = [f"at most {fits:.0f} fps", "a smaller crop"]
        options += {"raw": ["the lossless stream", "H.264"], "lossless": ["MJPEG or H.264"]}.get(fmt, [])
        if share > 1:
            worst = "red"
            lines.append(f"{c['serial']}: needs {about}{_mb_s(need)}, the network carries {_mb_s(link)}: the camera's "
                         f"buffer will fill and frames will be lost. Use {', '.join(options)}")
        else:
            worst = _worse(worst, "warn")
            lines.append(f"{c['serial']}: needs {about}{_mb_s(need)} of {_mb_s(link)}: tight, it would catch up only "
                         f"slowly after an interruption. Better: {', '.join(options)}")
    return Verdict("network", worst, "; ".join(lines), detail=detail) if lines else None


def _disk(cams: list[_Cam], m: MachineProfile, enc_load: float | None) -> Verdict:
    """Write speed, rule (a), and rule (c) / time until the reserve, as one verdict."""
    speed, space = _disk_parts(cams, m, enc_load)
    return Verdict("disk", _worse(speed.level, space.level), f"{speed.message}; {space.message}",
                   refuse=space.refuse, detail={**speed.detail, **space.detail})


def _disk_parts(cams: list[_Cam], m: MachineProfile, enc_load: float | None) -> tuple[Verdict, Verdict]:
    raw_rate = sum(c.raw_bytes_s for c in cams)
    out_rate = sum(c.raw_bytes_s * c.ratio for c in cams)
    write_rate = raw_rate + out_rate                    # RAW first, then the finished video
    avail = m.disk_free_bytes - C.DISK_RESERVE_BYTES
    behind = max(0.0, 1.0 - 1.0 / enc_load) if enc_load else 0.0    # share of RAW the encoder cannot keep up with
    # speed
    if m.disk_write_bytes_s:
        frac = write_rate / m.disk_write_bytes_s
        level = "red" if frac > 1 else ("warn" if frac > DISK_TIGHT else "ok")
        verdict = "too slow: record to a faster disk" if level == "red" else ("tight" if level == "warn" else "OK")
        speed = Verdict("disk", level, f"needs {_mb_s(write_rate)}, sustains {_mb_s(m.disk_write_bytes_s)} — {verdict}",
                        detail={"write_bytes_s": write_rate, "sustained_bytes_s": m.disk_write_bytes_s})
    else:
        speed = Verdict("disk", "warn", f"needs {_mb_s(write_rate)}; disk speed not measured")

    # rule (a): one minimal chunk + its encoded copy + the backlog over it
    chunk_s = MIN_CHUNK_S
    need_a = sum(c.raw_bytes_s * chunk_s * (1 + c.ratio) for c in cams) + raw_rate * chunk_s * behind
    if avail < need_a:
        return speed, (Verdict("disk_space", "red",
                                f"(a) {_gb(max(avail, 0))} free after the {_gb(C.DISK_RESERVE_BYTES)} reserve cannot "
                                f"hold one chunk ({chunk_s:.0f} s of RAW plus its video, {_gb(need_a)}): frames would "
                                "be lost. Free disk space or record to another disk.", refuse=True,
                                detail={"available": avail, "needed": need_a}))

    # duration: rule (c) for fixed, time until the reserve for free runs
    consume = out_rate + raw_rate * behind              # bytes/s the disk fills at in steady state
    fixed = [c for c in cams if c.duration]
    if fixed and len(fixed) == len(cams):
        need = sum(c.raw_bytes_s * c.ratio * float(c.duration) for c in cams) + \
            sum(c.raw_bytes_s * behind * float(c.duration) for c in cams)
        if need > avail:
            space = (Verdict("disk_space", "red",
                                    f"(c) the fixed duration needs ~{_gb(need)} (video plus RAW backlog) but only "
                                    f"{_gb(avail)} is free after the reserve. Shorten the duration, use H.264/H.265, "
                                    "lower resolution, or free disk space.", refuse=True,
                                    detail={"available": avail, "needed": need}))
        else:
            level = "warn" if need > 0.8 * avail else "ok"
            space = Verdict("disk_space", level, f"the recording needs ~{_gb(need)} of {_gb(avail)} free — "
                            f"{'tight' if level == 'warn' else 'OK'}", detail={"available": avail, "needed": need})
    else:
        hours = avail / consume / 3600 if consume > 0 else float("inf")
        level = "red" if hours < FREE_RUN_RED_H else ("warn" if hours < FREE_RUN_WARN_H else "ok")
        space = (Verdict("disk_space", level,
                                f"free run: about {_hours(hours)} until the disk reserve ({_gb(avail)} free at "
                                f"~{_mb_s(consume)}); the recording then stops cleanly (no loss)",
                                detail={"available": avail, "bytes_s": consume, "hours_until_reserve": hours}))
    return speed, space


def _worse(a: str, b: str) -> str:
    order = {"ok": 0, "warn": 1, "red": 2}
    return a if order[a] >= order[b] else b


def _encoder(cams: list[_Cam], m: MachineProfile) -> tuple[Verdict, float | None]:
    cpu_cams = [c for c in cams if not is_gpu(c.codec)]
    load, missing = _load(m.encoder_fps, cams, m)
    if load is None:
        return Verdict("encoder", "warn", f"encoder speed not measured for {', '.join(missing)} on this PC "
                                          "(run `camrec bench`)"), None
    advice = []
    if any(codec_family(c.codec) == "H265" for c in cpu_cams):
        advice.append("H.264 instead of H.265")
    if cpu_cams:
        advice.append("a GPU encoder")
    advice += ["fewer cameras", "lower resolution or fps"]
    if load > 1.0:
        msg = (f"encoding needs {load:.1f}× what this PC can do — insufficient: the RAW backlog grows and is "
               f"finished after the recording. Consider {', '.join(advice)}.")
        return Verdict("encoder", "red", msg, detail={"load": load}), load
    if load * ENCODER_MARGIN > 1.0:
        return Verdict("encoder", "warn", f"encoding uses {load * 100:.0f}% of this PC — tight. Consider "
                                          f"{', '.join(advice)}.", detail={"load": load}), load
    return Verdict("encoder", "ok", f"encoding uses {load * 100:.0f}% of this PC — OK", detail={"load": load}), load


def _verify(cams: list[_Cam], m: MachineProfile, enc_load: float | None) -> tuple[Verdict, float | None]:
    vload, missing = _load(m.verify_fps, [_Cam(c.serial, c.width, c.height, c.fps, c.bpp, codec_family(c.codec),
                                               c.duration) for c in cams], m)
    if vload is None:
        return Verdict("verify", "warn", f"verification speed not measured for {', '.join(missing)} "
                                         "(run `camrec bench`)"), None
    cpu_enc = sum(c.fps / (_rate_at(m.encoder_fps, c, m) or float("inf")) for c in cams if not is_gpu(c.codec))
    total = cpu_enc + vload
    raw = sum(c.raw_bytes_s for c in cams)
    if total > 1.0:
        grow = raw * (1 - 1 / total) * 3600
        return Verdict("verify", "red", f"encode + verification need {total:.1f}× the CPU — backlog grows "
                                        f"~{_gb(grow)}/h (finished after the recording)",
                       detail={"load": total}), vload
    level = "warn" if total * ENCODER_MARGIN > 1.0 else "ok"
    return Verdict("verify", level, f"verification uses {vload * 100:.0f}% of the CPU "
                                    f"({total * 100:.0f}% with encoding) — {'tight' if level == 'warn' else 'OK'}",
                   detail={"load": total}), vload


def _gpu_sessions(cams: list[_Cam], m: MachineProfile) -> Verdict:
    gpu = [c for c in cams if is_gpu(c.codec)]
    if not gpu:
        return Verdict("gpu_sessions", "ok", "no GPU encoder in use")
    limit = m.gpu_sessions
    if limit is None:
        return Verdict("gpu_sessions", "warn", f"{len(gpu)} GPU encode session(s); this GPU's session limit is "
                                               "unknown — cameras beyond it must be set to the CPU encoder")
    if len(gpu) > limit:
        extra = ", ".join(c.serial for c in gpu[limit:])
        return Verdict("gpu_sessions", "warn", f"the GPU allows {limit} encode session(s) for {len(gpu)} cameras: "
                                               f"set {extra} to the CPU encoder (the recorder never switches "
                                               "encoders on its own)", detail={"limit": limit, "wanted": len(gpu)})
    return Verdict("gpu_sessions", "ok", f"{len(gpu)} of {limit} GPU encode sessions — OK")


def _ram(cams: list[_Cam], m: MachineProfile) -> Verdict:
    largest = max(c.frame_bytes for c in cams)
    min_single = C.POOL_MIN_FRAMES * largest + C.RAM_HEADROOM_BYTES
    if m.ram_available_bytes < min_single:
        return Verdict("ram", "red", f"(b) {m.ram_available_bytes / 2**20:,.0f} MiB free RAM is below the minimal "
                                     f"recording buffer ({min_single / 2**20:,.0f} MiB): close programs or lower the "
                                     "resolution", refuse=True, detail={"available": m.ram_available_bytes,
                                                                        "min_single": min_single})
    share = (m.ram_available_bytes - C.RAM_HEADROOM_BYTES) / len(cams)
    short = [c.serial for c in cams if share < C.POOL_MIN_FRAMES * c.frame_bytes]
    if short:
        return Verdict("ram", "red", f"RAM share {share / 2**20:,.0f} MiB per camera is below the minimal buffer for "
                                     f"{', '.join(short)}: those cameras will be refused at start")
    two_s = [c.serial for c in cams if share < 2 * c.fps * c.frame_bytes]
    if two_s:
        return Verdict("ram", "warn", f"RAM share {share / 2**20:,.0f} MiB per camera holds less than 2 s of video "
                                      f"for {', '.join(two_s)} — tight")
    return Verdict("ram", "ok", f"RAM share {share / 2**20:,.0f} MiB per camera — OK")


def _cpu(cams: list[_Cam], m: MachineProfile, enc_load: float | None, ver_load: float | None) -> Verdict:
    cpu_enc = sum(c.fps / (_rate_at(m.encoder_fps, c, m) or float("inf")) for c in cams if not is_gpu(c.codec))
    work = (cpu_enc + (ver_load or 0.0)) * m.cores + ACQ_CORES_PER_CAMERA * len(cams)
    level = "red" if work > m.cores else ("warn" if work > 0.8 * m.cores else "ok")
    unknown = "" if enc_load is not None and ver_load is not None else " (encoder/verify speed partly unmeasured)"
    return Verdict("cpu", level, f"needs ~{work:.1f} of {m.cores} cores{unknown} — "
                                 f"{'insufficient' if level == 'red' else ('tight' if level == 'warn' else 'OK')}",
                   detail={"cores_needed": work})


# ---------------------------------------------------------------------------- entry points

def plan(cameras: Iterable[Mapping], output_dir: Path | str, duration: float | None = None, codec: str = "FFV1",
         machine: MachineProfile | None = None, env: Mapping[str, str] | None = None) -> CapacityPlan:
    cameras = list(cameras)
    cams = _cams(cameras, codec, duration)
    if not cams:
        raise ValueError("no cameras to plan for")
    m = machine or measure_machine(output_dir, env)
    usb = _usb(cams, m)
    enc, enc_load = _encoder(cams, m)
    ver, ver_load = _verify(cams, m, enc_load)
    cpu_load = ver.detail.get("load") or enc_load       # encode + verify share the CPU: the backlog follows both
    verdicts = [usb, _disk(cams, m, cpu_load), enc, ver, _gpu_sessions(cams, m), _ram(cams, m),
                _cpu(cams, m, enc_load, ver_load)]
    network = network_verdict(cameras)
    if network is not None:
        verdicts.append(network)
    return CapacityPlan(verdicts, m, [asdict(c) for c in cams])


def hard_refusals(cameras: Iterable[Mapping], output_dir: Path | str, duration: float | None, codec: str,
                  machine: MachineProfile) -> list[Verdict]:
    """Only rules (a)-(c): what `start` checks for one camera (no slow measurements)."""
    return [v for v in plan(cameras, output_dir, duration, codec, machine).verdicts if v.refuse]


def machine_from(data: Mapping | MachineProfile) -> MachineProfile:
    if isinstance(data, MachineProfile):
        return data
    known = {f for f in MachineProfile.__dataclass_fields__}
    return MachineProfile(**{k: v for k, v in data.items() if k in known})


_disk_speed_cache: dict[str, float] = {}


def measure_disk_write(folder: Path, seconds: float = 2.0, max_bytes: int = 512 << 20) -> float | None:
    """Sequential write + fsync on the target folder (cached per folder for this process)."""
    folder = Path(folder)
    key = str(folder.resolve())
    if key in _disk_speed_cache:
        return _disk_speed_cache[key]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f".camrec_disk_test_{os.getpid()}.tmp"
    block = os.urandom(4 << 20)
    written = 0
    try:
        t0 = time.perf_counter()
        with open(path, "wb", buffering=0) as fh:
            while written < max_bytes and time.perf_counter() - t0 < seconds:
                fh.write(block)
                written += len(block)
            os.fsync(fh.fileno())
        dt = time.perf_counter() - t0
    except OSError:
        return None
    finally:
        try:
            path.unlink()
        except OSError:
            pass
    rate = written / dt if dt > 0 else None
    if rate:
        _disk_speed_cache[key] = rate
    return rate


def measure_machine(output_dir: Path | str, env: Mapping[str, str] | None = None,
                    disk_test: bool = True) -> MachineProfile:
    """This PC, now. A fake rig's `machine` replaces the measurement in tests."""
    from camrec.testing.rig import FakeRig
    env = os.environ if env is None else env
    rig = FakeRig.from_env(env) if env.get("CAMREC_FAKE_RIG") else None
    if rig is not None and rig.machine:
        return machine_from(rig.machine)
    from camrec.core.disk import free_bytes
    from camrec.core.speed import saved_speed_table
    from camrec.platform.compat import available_ram_bytes
    out = Path(output_dir)
    probe_dir = out if out.exists() else next((p for p in out.parents if p.exists()), out)
    measured = {}
    ram = available_ram_bytes()
    if rig is not None:
        ram = 4 << 30  # synthetic camera runs are independent of the host's transient free RAM
    measured["ram"] = "fake rig default" if rig is not None else ("os" if ram is not None else
                                                             "unknown (assumed 4 GiB)")
    speed = saved_speed_table() or {}
    enc = {}
    for codec in C.CODECS:
        v = (speed.get(codec) or {}).get(C.DEFAULT_PRESET if not C.CODECS[codec]["lossless"] else "-")
        if v:
            enc[codec] = float(v)
    measured["encoder_fps"] = "speed table (CHECK this PC)" if enc else "not measured"
    return MachineProfile(
        cores=os.cpu_count() or 1,
        ram_available_bytes=int(ram if ram is not None else 4 << 30),
        disk_write_bytes_s=measure_disk_write(probe_dir) if disk_test else None,
        disk_free_bytes=int(free_bytes(probe_dir, env)),
        usb_controllers={}, encoder_fps=enc, verify_fps={}, gpu_sessions=None,
        fps_pixels=int(speed["pixels"]) if enc and speed.get("pixels") else None, measured=measured)
