"""Probe a connected camera: read what the camera reports, compare it with the matched descriptor (design §7).

The passive tier only reads nodes. The active tier also changes settings (binning read-back, a short chunk
grab) and restores the camera afterwards; it never runs while the camera is recording (the camera lock).
On a conflict the camera wins for the session and the conflict is reported (class P, design §4).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from camrec.drivers import base, get_driver
from camrec.errors import AmbiguousMatch, CamrecError
from camrec.models import schema
from camrec.models.match import Match, provisional

# camera node -> descriptor field the probe fills (passive tier)
_AUTO_NODES = ("ExposureAuto", "GainAuto", "BalanceWhiteAuto", "BlackLevelAuto", "GammaAuto", "TonalRangeAuto",
               "AutoFunctionROIUseBrightness", "BslAutoFunctionROIUseBrightness")
CONFLICT_HELP = {
    "sensor": "the camera's sensor size differs from the descriptor (a different model or firmware?)",
    "metadata.chunks": "declared chunk selectors the camera does not offer; those metadata fields stay empty",
    "io.lines": "declared I/O lines the camera does not have",
    "pixel.formats": "the camera does not offer Mono8",
}


@dataclass
class Conflict:
    key: str
    declared: Any
    camera: Any
    cls: str = "P"
    resolution: str = "camera wins"
    message: str = ""


@dataclass
class ProbeResult:
    serial: str
    info: base.DeviceInfo
    match: Match
    fields: dict[str, Any]
    conflicts: list[Conflict] = field(default_factory=list)
    active: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def descriptor_id(self) -> str:
        return self.match.descriptor.id

    def to_dict(self) -> dict[str, Any]:
        return {"serial": self.serial, "device": asdict(self.info), "descriptor": self.descriptor_id,
                "match_kind": self.match.kind, "level_record": self.match.level_record,
                "level_sync": self.match.level_sync, "fields": self.fields,
                "conflicts": [asdict(c) for c in self.conflicts], "active": self.active, "warnings": self.warnings}


def full_env(env: Mapping[str, str] | None) -> dict[str, str]:
    return {**os.environ, **(env or {})}


def find_device(serial: str, env: Mapping[str, str]) -> base.DeviceInfo:
    from camrec.controller.controller import enumerate_devices
    for info in enumerate_devices(env):
        if info.serial == serial:
            return info
    raise CamrecError(f"camera {serial} not found (is it connected, and not open in another program?)")


def match_device(info: base.DeviceInfo, library=None) -> Match:
    from camrec.models.library import Library
    lib = library if library is not None else Library()
    try:
        return lib.match(info, info.route or None)
    except AmbiguousMatch as exc:
        return provisional(lib, info, note=str(exc))


def _node(handle, name: str) -> base.RawNode | None:
    try:
        return handle.raw_node(name)
    except Exception:  # noqa: BLE001 - a node the route cannot read is simply absent
        return None


def read_fields(handle, info: base.DeviceInfo) -> dict[str, Any]:
    """Passive tier: every probeable field the camera reports (dotted descriptor keys)."""
    caps: base.Capabilities = handle.caps
    f: dict[str, Any] = {
        "match.vendor": schema.normalise_vendor(info.vendor), "match.model": info.model,
        "match.interfaces": [info.interface], "match.firmware": info.firmware,
        "identity.scan_type": info.scan_type,
        "sensor.width_px": int(caps.width_max), "sensor.height_px": int(caps.height_max),
        "pixel.vendor_formats": list(caps.pixel_formats),
        "binning.factors": list(caps.binning_factors),
        "roi.width_inc": caps.roi_increments[0], "roi.height_inc": caps.roi_increments[1],
        "roi.offset_x_inc": caps.roi_increments[2], "roi.offset_y_inc": caps.roi_increments[3],
        "io.line_names": list(caps.lines), "timing.tick_hz": caps.tick_hz,
        "controls.frame_rate.max": caps.fps_max, "trigger.available": bool(caps.trigger),
        "metadata.fields": sorted(m.value for m in caps.metadata),
    }
    if caps.exposure_us_range:
        f["controls.exposure.min_us"], f["controls.exposure.max_us"] = caps.exposure_us_range
    if caps.gain_db_range:
        f["controls.gain.min"], f["controls.gain.max"] = caps.gain_db_range
    pf = _node(handle, "PixelFormat")
    if pf is not None and pf.entries:
        f["pixel.vendor_formats"] = list(pf.entries)
    sel = _node(handle, "ChunkSelector")
    f["metadata.chunk_selectors"] = list(sel.entries) if sel is not None else []
    f["processing.auto_nodes"] = [n for n in _AUTO_NODES if _node(handle, n) is not None]
    for key, name in (("binning.selectors", "BinningSelector"), ("trigger.sources", "TriggerSource"),
                      ("trigger.selectors", "TriggerSelector"), ("trigger.activations", "TriggerActivation")):
        node = _node(handle, name)
        if node is not None and node.entries:
            f[key] = list(node.entries)
    for key, name in (("timing.tick_frequency_node", "TimestampTickFrequency"),
                      ("timing.tick_frequency_node", "GevTimestampTickFrequency")):
        node = _node(handle, name)
        if node is not None and node.value is not None:
            f[key] = name
    return f


def find_conflicts(d, fields: Mapping[str, Any]) -> list[Conflict]:
    """Declared values the camera contradicts (camera wins). '"to_probe"' and absent values never conflict."""
    out: list[Conflict] = []
    w, h = d.get("sensor.width_px"), d.get("sensor.height_px")
    if isinstance(w, int) and isinstance(h, int) and (w, h) != (fields["sensor.width_px"], fields["sensor.height_px"]):
        out.append(Conflict("sensor", f"{w}x{h}", f"{fields['sensor.width_px']}x{fields['sensor.height_px']}",
                            message=CONFLICT_HELP["sensor"]))
    chunks = d.get("metadata.chunks") or {}
    offered = set(fields.get("metadata.chunk_selectors") or [])
    missing = sorted(c["selector"] for c in chunks.values() if isinstance(c, dict) and c.get("selector")
                     and c["selector"] not in offered)
    if missing:
        out.append(Conflict("metadata.chunks", missing, sorted(offered),
                            message=f"{CONFLICT_HELP['metadata.chunks']}: {', '.join(missing)}"))
    lines = [ln.get("name") for ln in (d.get("io.lines") or []) if isinstance(ln, dict)]
    have = set(fields.get("io.line_names") or [])
    gone = [n for n in lines if n and n not in have]
    if gone:
        out.append(Conflict("io.lines", gone, sorted(have), message=f"{CONFLICT_HELP['io.lines']}: {', '.join(gone)}"))
    if "Mono8" not in (fields.get("pixel.vendor_formats") or []):
        out.append(Conflict("pixel.formats", "Mono8", fields.get("pixel.vendor_formats"),
                            message=CONFLICT_HELP["pixel.formats"]))
    return out


def _active_tier(handle, fields: dict[str, Any]) -> dict[str, Any]:
    """Change settings, read them back, grab a few frames with every chunk on, then restore."""
    out: dict[str, Any] = {}
    snapshot = {n: _node(handle, n) for n in ("ExposureTime", "Gain", "AcquisitionFrameRate")}
    factors = []
    for b in fields.get("binning.factors") or [1]:
        applied = handle.apply(base.ImageSettings(binning=(b, b)))
        if tuple(applied.values.get("binning", ())) == (b, b):
            factors.append(b)
    out["binning.factors_read_back"] = factors
    enabled = handle.enable_metadata(set(base.MetaField))
    out["metadata.fields_enabled"] = sorted(m.value for m in enabled)
    handle.apply(base.ImageSettings())
    seen: dict[str, bool] = {}
    handle.start(64 * 1024 * 1024)
    try:
        for _ in range(3):
            r = handle.retrieve(2.0)
            if isinstance(r, base.Frame):
                m = r.meta
                for k, v in (("timestamp", m.camera_ts_ticks), ("frame_id", m.frame_id), ("exposure", m.exposure_us),
                             ("gain", m.gain_db), ("line_status", m.line_status), ("counter", m.trigger_counter),
                             ("crc", m.crc_ok)):
                    seen[k] = seen.get(k, False) or v is not None
                r.release()
    finally:
        handle.stop()
    out["metadata.fields_delivered"] = sorted(k for k, v in seen.items() if v)
    restore = base.ImageSettings(
        exposure_us=snapshot["ExposureTime"].value if snapshot["ExposureTime"] else None,
        gain_db=snapshot["Gain"].value if snapshot["Gain"] else None,
        fps=snapshot["AcquisitionFrameRate"].value if snapshot["AcquisitionFrameRate"] else None)
    handle.apply(restore)
    handle.enable_metadata(set())
    return out


def probe(serial: str, env: Mapping[str, str] | None = None, active: bool = False, library=None) -> ProbeResult:
    env = full_env(env)
    info = find_device(serial, env)
    m = match_device(info, library)
    handle = get_driver(info.vendor, env).open(serial)
    try:
        fields = read_fields(handle, info)
        result = ProbeResult(serial, info, m, fields, find_conflicts(m.descriptor, fields))
        if active:
            result.active = _active_tier(handle, fields)
        unhandled = sorted(set(fields["processing.auto_nodes"]) -
                           {a.get("node") for a in (m.descriptor.get("processing.autos_off") or [])})
        if unhandled:
            result.warnings.append(f"auto node(s) not switched off by the descriptor: {', '.join(unhandled)}")
        return result
    finally:
        handle.close()
