"""PiOpsin cameras (https://github.com/jyotirmay-neuro/piopsin): a Raspberry Pi and a camera module on the network.

These cameras are *buffered*: every frame stays on the camera until it has been released here, so a network outage
delays frames but does not lose them. The driver reports what is going on through `flow()` and raises DeviceLost only
when frames cannot be recovered over the connection any more, such as after a power cut at the camera.

Cameras announce themselves on the local network. Those behind a router are listed by address in the setting
`piopsin_hosts` or the environment variable CAMREC_PIOPSIN_HOSTS (`host` or `host:port`, separated by commas).
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from camrec.core.log import log
from camrec.drivers import base

HOSTS_VAR = "CAMREC_PIOPSIN_HOSTS"
KEY_VAR = "CAMREC_PIOPSIN_KEY"
DISCOVERY_S = 0.7
FOUND_VALID_S = 5.0
LINK_VALID_S = 600.0
DEFAULT_STREAM_FORMAT = "lossless"
# camera setting -> the node name other cameras use for it (GenICam SFNC), for the node browser and the model library
_NODES = {"ExposureTime": "exposure_us", "Gain": "gain_db", "AcquisitionFrameRate": "fps", "PixelFormat": "pixel_format",
          "StreamFormat": "stream_format", "StreamQuality": "quality"}

_link_speed: dict[str, tuple[float, float]] = {}       # serial -> (measured at, bytes/s)


def _library():
    try:
        from piopsin import client
    except ImportError as exc:
        raise ImportError(f"the piopsin package is not installed ({exc})") from exc
    return client


def _setting(name: str) -> str:
    try:
        from camrec.settings import store
        return str(store.load().get(name) or "")
    except Exception:  # noqa: BLE001 - an unreadable settings file never hides a camera
        return ""


class PiopsinHandle:
    def __init__(self, camera, info: base.DeviceInfo):
        self._client = _library()
        self._cam = camera
        self.info = info
        d = camera.device
        meta = {base.MetaField.TIMESTAMP, base.MetaField.FRAME_ID, base.MetaField.EXPOSURE, base.MetaField.GAIN,
                base.MetaField.CRC}
        lines = tuple(d.get("lines") or ())
        if lines:
            meta |= {base.MetaField.LINE_STATUS, base.MetaField.COUNTER}
        self.caps = base.Capabilities(
            width_max=int(d["width_max"]), height_max=int(d["height_max"]), pixel_formats=tuple(d["pixel_formats"]),
            binning_factors=tuple(d.get("binning") or (1,)), roi_increments=tuple(d.get("roi_increments") or (1, 1, 1, 1)),
            fps_max=d.get("fps_max"), exposure_us_range=tuple(d["exposure_us"]) if d.get("exposure_us") else None,
            gain_db_range=tuple(d["gain_db"]) if d.get("gain_db") else None, lines=lines, metadata=frozenset(meta),
            tick_hz=float(d.get("tick_hz") or 1e9), trigger="external" in (d.get("trigger") or ()), buffered=True)
        self._settings: dict[str, Any] = {}
        self._applied: dict[str, Any] = {}
        self._metadata: set[base.MetaField] = set()
        self._segment = 0
        self._tick_reset = False
        self._boot_id = d.get("boot_id")
        self._delivered = 0
        self._streaming = False
        self._opened = False
        self._gate, self._pre_trigger_s = False, 0.0

    # ------------------------------------------------------------------ configuration

    def _control(self) -> None:
        """Take control of the camera on first need: merely looking at its limits must not."""
        if not self._opened:
            self._call(self._cam.open)
            self._opened = True

    def _call(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except self._client.LinkDown as exc:
            raise base.DeviceLost(str(exc)) from exc
        except self._client.CameraError as exc:
            raise base.DriverError(str(exc)) from exc

    def lock_fixed(self) -> list[str]:
        self._control()
        return []               # the camera has no automatic exposure, gain or white balance to switch off

    def apply(self, settings: base.ImageSettings) -> base.Applied:
        self._control()
        self._settings.update(
            exposure_us=settings.exposure_us, gain_db=settings.gain_db, fps=settings.fps, binning=int(settings.binning[0]),
            roi=[int(v) for v in settings.roi] if settings.roi else None, pixel_format=settings.pixel_format,
            stream_format=settings.stream_format or DEFAULT_STREAM_FORMAT, quality=settings.stream_quality or 0)
        self._gate, self._pre_trigger_s = settings.ttl_start, settings.pre_trigger_s
        return self._apply()

    def _apply(self) -> base.Applied:
        held = self._call(self._cam.apply, **self._settings)
        self._applied = dict(held.values)
        v = self._applied
        values = {**v, "roi": tuple(int(x) for x in v["roi"]), "binning": (int(v["binning"]),) * 2}
        return base.Applied(values, list(held.warnings))

    def configure_io(self, io: base.IoConfig) -> base.Applied:
        trigger = "off" if io.clock == "free-run" else "external"
        if trigger == "external" and not self.caps.trigger:
            raise base.DriverError(f"{self.info.model} {self.info.serial} has no trigger input")
        self._assign_lines(io.roles)
        if trigger != self._settings.get("trigger", "off"):
            self._settings["trigger"] = trigger
            return self._apply()
        return base.Applied({"clock": io.clock, "roles": dict(io.roles)})

    def _assign_lines(self, roles: dict[str, str]) -> None:
        """Which GPIO does what is kept by the camera; a role chosen here is written there."""
        present = {line["name"]: line for line in self._cam.device.get("line_config") or []}
        changed = False
        for role, name in roles.items():
            action = {"trigger_in": "trigger", "exposure_out": "exposure"}.get(role)
            if action is None or not name.startswith("GPIO"):
                raise base.DriverError(f"{role} is not available on {name} of this camera")
            if (present.get(name) or {}).get("action") != action:
                present = {n: line for n, line in present.items() if line["action"] != action}
                present[name] = {"gpio": int(name[4:]), "action": action}
                changed = True
        if changed:
            lines = [{k: v for k, v in line.items() if k not in ("name", "direction")} for line in present.values()]
            self._call(self._cam.set_lines, lines)

    def enable_metadata(self, want: set[base.MetaField]) -> set[base.MetaField]:
        self._metadata = set(want) & self.caps.metadata
        return set(self._metadata)

    # ------------------------------------------------------------------ acquisition

    def start(self, buffers_bytes: int) -> None:
        self._start(preview=False)

    def start_preview(self) -> None:
        self._start(preview=True)

    def _start(self, preview: bool) -> None:
        self._control()
        if not self._applied:
            self.apply(base.ImageSettings())
        self._call(self._cam.start, preview=preview, gate=self._gate and not preview,
                   pre_trigger_s=self._pre_trigger_s)
        self._streaming = True
        self._delivered = 0

    def retrieve(self, timeout_s: float) -> base.Frame | base.Timeout | base.GrabFailed | base.EndOfStream:
        if not self._streaming:
            raise base.DriverError("retrieve() before start()")
        t0 = time.monotonic()
        try:
            item = self._cam.read(timeout_s)
        except self._client.StreamEnded as end:
            self._streaming = False
            info = end.info
            return base.EndOfStream(str(info.get("error") or info.get("reason") or "ended"),
                                    trailing_missing=int(info.get("trailing_dropped") or 0))
        except self._client.CameraError as exc:
            self._streaming = False
            raise base.DeviceLost(str(exc)) from exc
        if item is None:
            return base.Timeout(time.monotonic() - t0)
        if isinstance(item, self._client.BadFrame):
            return base.GrabFailed(item.reason, item.seq)
        self._delivered += 1
        m, on = item.meta, self._metadata
        F = base.MetaField
        meta = base.FrameMeta(
            frame_id=m.frame_id if F.FRAME_ID in on else None, block_id=m.seq,
            camera_ts_ticks=m.timestamp_ns if F.TIMESTAMP in on else None, tick_hz=self.caps.tick_hz,
            exposure_us=m.exposure_us if F.EXPOSURE in on else None, gain_db=m.gain_db if F.GAIN in on else None,
            line_status=m.line_status if F.LINE_STATUS in on else None,
            trigger_counter=m.trigger_count if F.COUNTER in on else None,
            crc_ok=True if F.CRC in on else None,           # a frame with a wrong checksum never gets here
            width=m.width, height=m.height, offset_x=m.offset_x, offset_y=m.offset_y,
            pixel_format=m.pixel_format.name, significant_bits=_bits(m.pixel_format), segment=self._segment,
            tick_reset=self._tick_reset, host_ns_at_capture=self._cam.to_host_ns(m.timestamp_ns))
        return base.Frame(item.pixels, meta, on_release=item.release)

    def flow(self) -> base.FlowState:
        f = self._cam.flow()
        return base.FlowState(f.state, f.pending, f.link_down_s, f.buffer_fill)

    def finish(self) -> None:
        self._call(self._cam.finish)

    def stats(self) -> base.TransportStats:
        return base.TransportStats(delivered=self._delivered, camera_dropped=self._cam.flow().dropped)

    def stop(self) -> None:
        if self._streaming or self._opened:
            self._streaming = False
            try:
                self._cam.stop()
            except self._client.CameraError as exc:
                log.debug(f"{self.info.serial}: stop: {exc}")

    def reopen(self) -> base.Applied:
        self._streaming = False
        self._call(self._cam.open)
        boot_id = self._cam.device.get("boot_id")
        applied = self._apply() if self._settings else self.apply(base.ImageSettings())
        self._tick_reset = boot_id != self._boot_id         # the camera restarted, and its clock with it
        self._boot_id = boot_id
        self._segment += 1
        return applied

    # ------------------------------------------------------------------ inspection

    def link_bytes_s(self) -> float | None:
        """Measured speed of the network connection (remembered for some minutes)."""
        at, rate = _link_speed.get(self.info.serial, (0.0, 0.0))
        if rate and time.monotonic() - at < LINK_VALID_S:
            return rate
        try:
            rate = self._cam.measure_link(0.5)
        except self._client.CameraError:
            return None
        if rate:
            _link_speed[self.info.serial] = (time.monotonic(), rate)
        return rate

    def camera_status(self) -> dict[str, Any]:
        """The camera's own report: health, warnings and streams it kept. {} when it cannot be reached."""
        try:
            return self._cam.status()
        except self._client.CameraError:
            return {}

    def snapshot_config(self, path: Path) -> None:
        status = self.camera_status()
        Path(path).write_text(json.dumps({
            "route": "piopsin", "device": self._cam.device, "settings": self._applied, "health": status.get("health"),
            "warnings": status.get("warnings")}, indent=1, default=str), encoding="utf-8")

    def raw_node(self, name: str) -> base.RawNode | None:
        c, d = self.caps, self._cam.device
        if name in ("Width", "Height", "OffsetX", "OffsetY"):
            i = ("OffsetX", "OffsetY", "Width", "Height").index(name)
            roi = self._applied.get("roi") or (0, 0, c.width_max, c.height_max)
            limit = {"Width": c.width_max, "Height": c.height_max}.get(name)
            return base.RawNode(name, int(roi[i]), False, max=limit, inc=c.roi_increments[(2, 3, 0, 1)[i]])
        key = _NODES.get(name)
        if key is None:
            return None
        value = self._applied.get(key)
        if key == "fps":
            return base.RawNode(name, value, True, max=c.fps_max)
        if key == "exposure_us" and c.exposure_us_range:
            return base.RawNode(name, value, True, min=c.exposure_us_range[0], max=c.exposure_us_range[1])
        if key == "gain_db" and c.gain_db_range:
            return base.RawNode(name, value, True, min=c.gain_db_range[0], max=c.gain_db_range[1])
        entries = {"pixel_format": c.pixel_formats, "stream_format": tuple(d.get("stream_formats") or ())}.get(key, ())
        return base.RawNode(name, value, True, entries=entries)

    def write_raw_node(self, name: str, value: Any) -> base.RawNode:
        key = _NODES.get(name)
        if key is None:
            raise base.DriverError(f"{name}: unavailable or not writable")
        self._control()
        before = self._settings.get(key)
        self._settings[key] = value
        try:
            self._apply()
        except base.DriverError:
            self._settings[key] = before
            raise
        after = self.raw_node(name)
        if after is None or after.value != value:
            raise base.DriverError(f"{name}: read-back did not match {value!r}")
        return after

    def on_removed(self, callback: Callable[[], None]) -> None:
        pass            # a silent network link is not a removed camera; retrieve() raises DeviceLost when it is

    def close(self) -> None:
        self._streaming = False
        self._cam.close()


def _bits(pixel_format) -> int:
    from piopsin.protocol import significant_bits

    return significant_bits(pixel_format)


class PiopsinDriver:
    name = "piopsin"
    route = "piopsin"

    def __init__(self, env: Mapping[str, str] | None = None):
        self._env = os.environ if env is None else env
        self._client = _library()
        self._found: dict[str, tuple[str, int, base.DeviceInfo]] = {}
        self._found_at = float("-inf")

    @property
    def _key(self) -> str:
        return self._env.get(KEY_VAR) or _setting("piopsin_key")

    def _listed(self) -> list[tuple[str, int]]:
        from piopsin.protocol import DEFAULT_PORT

        text = self._env.get(HOSTS_VAR) or _setting("piopsin_hosts")
        out = []
        for entry in filter(None, (e.strip() for e in text.replace(";", ",").split(","))):
            host, _, port = entry.partition(":")
            if port and not port.isdigit():
                log.warning(f"PiOpsin camera address {entry!r} is not host or host:port; ignored")
                continue
            out.append((host, int(port or DEFAULT_PORT)))
        return out

    def _info(self, d: Mapping[str, Any]) -> base.DeviceInfo:
        from piopsin import __version__

        return base.DeviceInfo(vendor="piopsin", model=str(d["model"]), serial=str(d["serial"]), interface="network",
                               firmware=str(d.get("version") or ""), user_id=str(d.get("name") or ""),
                               route=self.route, sdk_version=__version__)

    def enumerate(self) -> list[base.DeviceInfo]:
        if time.monotonic() - self._found_at < FOUND_VALID_S and self._found:
            return [f[2] for f in self._found.values()]
        found: dict[str, tuple[str, int, base.DeviceInfo]] = {}
        for f in self._client.discover(DISCOVERY_S):
            found[f.serial] = (f.host, f.port, self._info(vars(f)))
        for host, port in self._listed():
            try:
                cam = self._client.Camera(host, port, key=self._key, timeout=2.0)
            except self._client.CameraError as exc:
                log.warning(f"PiOpsin camera at {host}:{port}: {exc}")
                continue
            d = cam.device
            cam.close()
            found[str(d["serial"])] = (host, port, self._info(d))
        self._found, self._found_at = found, time.monotonic()
        return [f[2] for f in found.values()]

    def open(self, serial: str) -> PiopsinHandle:
        for attempt in (1, 2):
            if serial not in self._found:
                self._found_at = float("-inf")
                self.enumerate()
            if serial not in self._found:
                raise base.DeviceNotFound(f"no PiOpsin camera with serial {serial!r} on the network")
            host, port, info = self._found[serial]
            try:
                cam = self._client.Camera(host, port, key=self._key, name=f"camrec on {_hostname()}")
            except self._client.LinkDown as exc:
                del self._found[serial]         # it may have a new address: look again once
                if attempt == 2:
                    raise base.DeviceNotFound(str(exc)) from exc
                continue
            except self._client.CameraError as exc:
                raise base.DriverError(str(exc)) from exc
            return PiopsinHandle(cam, info)
        raise AssertionError("unreachable")


def _hostname() -> str:
    import socket

    return socket.gethostname()
