"""Experiment profiles (TOML): which cameras, subjects, durations, clocks and groups a session uses.

Validation is strict and happens before any camera
is opened: unknown keys, out-of-range values, durations above 24:00:00, empty subject IDs and dangling group
members all raise ProfileError naming the exact key (e.g. "camera[0].duration").
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import tomlkit

from camrec import vendors
from camrec.errors import DurationTooLong, ProfileError
from camrec.settings import schema

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10
    import tomli as tomllib

PROFILE_SCHEMA_VERSION = 1
CAMERA_SETTING_KEYS = ("exposure_us", "gain_db", "fps", "binning", "binning_mode", "roi", "stream_format",
                       "stream_quality", "ttl_start", "pre_trigger_s")
_ROTATE_RE = re.compile(r"^(off|\d+(\.\d+)?h|at \d{2}:\d{2})$")


@dataclass
class SessionConfig:
    vendor: str
    route: str = ""
    codec: str = schema.get("codec").default
    encoder: str = schema.get("encoder").default
    chunk_minutes: float = schema.get("chunk_minutes").default
    output_dir: str = ""
    ram_buffer_bytes: int = 0


@dataclass
class CameraConfig:
    serial: str
    subject_id: str
    duration: timedelta | None = field(default_factory=lambda: schema.parse_duration(schema.get("duration").default))
    clock: str = "free-run"
    rotate_every: str = "off"
    settings: dict[str, Any] = field(default_factory=dict)     # per-camera overrides of camera-scope settings
    roles: dict[str, str] = field(default_factory=dict)        # named camera lines, checked against its descriptor


@dataclass
class GroupConfig:
    cameras: list[str]
    clock: str
    rate_hz: float
    sync_device: str = ""
    duration: timedelta | None = None


@dataclass
class Profile:
    session: SessionConfig
    cameras: list[CameraConfig]
    groups: list[GroupConfig] = field(default_factory=list)
    schema_version: int = PROFILE_SCHEMA_VERSION


# ---------------------------------------------------------------------------- loading

def _check_keys(where: str, table: dict, allowed: set[str], required: set[str] = frozenset()) -> None:
    for key in table:
        if key not in allowed:
            raise ProfileError(f"{where}.{key}: unknown key" if where else f"{key}: unknown key")
    for key in required:
        if key not in table:
            raise ProfileError(f"{where}.{key}: required")


def _duration(where: str, value: Any) -> timedelta | None:
    try:
        return schema.parse_duration(value)
    except DurationTooLong as exc:
        raise DurationTooLong(f"{where}: {exc}") from None
    except ProfileError as exc:
        raise ProfileError(f"{where}: {exc}") from None


def _setting(where: str, name: str, value: Any) -> Any:
    try:
        return schema.validate(name, value)
    except ProfileError as exc:
        raise ProfileError(f"{where}: {exc}") from None


def parse_profile(data: dict) -> Profile:
    _check_keys("", data, {"schema_version", "session", "camera", "group"}, {"session"})
    version = data.get("schema_version", PROFILE_SCHEMA_VERSION)
    if version != PROFILE_SCHEMA_VERSION:
        raise ProfileError(f"schema_version: {version!r} is not supported (this camrec reads version "
                           f"{PROFILE_SCHEMA_VERSION})")

    s = data["session"]
    _check_keys("session", s, {"vendor", "route", "codec", "encoder", "chunk_minutes", "output_dir", "ram_buffer_bytes"},
                {"vendor"})
    if not isinstance(s["vendor"], str) or not s["vendor"]:
        raise ProfileError("session.vendor: required (e.g. 'basler')")
    session = SessionConfig(vendor=s["vendor"].lower())
    if "route" in s:
        route = s["route"]
        if not isinstance(route, str) or route not in vendors.routes(session.vendor):
            raise ProfileError(f"session.route: {route!r} is unavailable for {session.vendor}")
        session.route = route
    for key in ("codec", "encoder", "chunk_minutes", "output_dir", "ram_buffer_bytes"):
        if key in s:
            setattr(session, key, _setting(f"session.{key}", key, s[key]))

    cameras: list[CameraConfig] = []
    seen: set[str] = set()
    for i, cam in enumerate(data.get("camera", [])):
        where = f"camera[{i}]"
        _check_keys(where, cam, {"serial", "subject_id", "duration", "clock", "rotate_every", "roles",
                                 *CAMERA_SETTING_KEYS},
                    {"serial", "subject_id"})
        serial = cam["serial"]
        if not isinstance(serial, str) or not serial:
            raise ProfileError(f"{where}.serial: required")
        if serial in seen:
            raise ProfileError(f"{where}.serial: {serial} appears twice")
        seen.add(serial)
        subject = cam["subject_id"]
        if not isinstance(subject, str) or not subject.strip():
            raise ProfileError(f"{where}.subject_id: required (a recording must say whose it is)")
        cc = CameraConfig(serial=serial, subject_id=subject.strip())
        if "duration" in cam:
            cc.duration = _duration(f"{where}.duration", cam["duration"])
        if "clock" in cam:
            cc.clock = _setting(f"{where}.clock", "clock", cam["clock"])
        if "rotate_every" in cam:
            if not isinstance(cam["rotate_every"], str) or not _ROTATE_RE.match(cam["rotate_every"]):
                raise ProfileError(f"{where}.rotate_every: use 'off', '<hours>h' or 'at HH:MM' "
                                   f"(got {cam['rotate_every']!r})")
            rule = cam["rotate_every"]
            if (rule.endswith("h") and float(rule[:-1]) <= 0) or (rule.startswith("at ") and
                    (int(rule[3:5]) > 23 or int(rule[6:8]) > 59)):
                raise ProfileError(f"{where}.rotate_every: interval must be positive and time must be HH:MM")
            cc.rotate_every = cam["rotate_every"]
        if "roles" in cam:
            roles = cam["roles"]
            if not isinstance(roles, dict):
                raise ProfileError(f"{where}.roles: expected role-to-line table")
            for role, line in roles.items():
                if role not in ("trigger_in", "exposure_out") or not isinstance(line, str) or not line:
                    raise ProfileError(f"{where}.roles.{role}: expected a named camera line")
            cc.roles = dict(roles)
        for key in CAMERA_SETTING_KEYS:
            if key in cam:
                cc.settings[key] = _setting(f"{where}.{key}", key, cam[key])
        cameras.append(cc)

    groups: list[GroupConfig] = []
    grouped: set[str] = set()
    for i, grp in enumerate(data.get("group", [])):
        where = f"group[{i}]"
        _check_keys(where, grp, {"cameras", "clock", "sync_device", "rate_hz", "duration"},
                    {"cameras", "clock", "rate_hz"})
        members = grp["cameras"]
        if not isinstance(members, list) or not members:
            raise ProfileError(f"{where}.cameras: a non-empty list of serials")
        for m in members:
            if m not in seen:
                raise ProfileError(f"{where}.cameras: {m!r} is not one of the profile's [[camera]] serials")
            if m in grouped or members.count(m) != 1:
                raise ProfileError(f"{where}.cameras: {m!r} belongs to more than one group")
        if grp["clock"] not in ("sync-device", "external"):
            raise ProfileError(f"{where}.clock: must be 'sync-device' or 'external' (got {grp['clock']!r})")
        rate = grp["rate_hz"]
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate <= 0:
            raise ProfileError(f"{where}.rate_hz: a frame rate above 0 (got {rate!r})")
        g = GroupConfig(cameras=list(members), clock=grp["clock"], rate_hz=float(rate))
        if grp["clock"] == "sync-device":
            if not grp.get("sync_device"):
                raise ProfileError(f"{where}.sync_device: required for clock = 'sync-device'")
            g.sync_device = str(grp["sync_device"])
        if "duration" in grp:
            g.duration = _duration(f"{where}.duration", grp["duration"])
        groups.append(g)
        grouped.update(members)

    return Profile(session=session, cameras=cameras, groups=groups, schema_version=version)


def load_profile(path: Path | str) -> Profile:
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ProfileError(f"{path}: not valid TOML ({exc})") from None
    return parse_profile(data)


# ---------------------------------------------------------------------------- saving

def to_toml(profile: Profile) -> str:
    doc = tomlkit.document()
    doc.add("schema_version", profile.schema_version)
    s = profile.session
    session = tomlkit.table()
    session.update({"vendor": s.vendor, "codec": s.codec, "encoder": s.encoder, "chunk_minutes": s.chunk_minutes})
    if s.route:
        session["route"] = s.route
    if s.output_dir:
        session["output_dir"] = s.output_dir
    if s.ram_buffer_bytes:
        session["ram_buffer_bytes"] = s.ram_buffer_bytes
    doc.add("session", session)
    cams = tomlkit.aot()
    for c in profile.cameras:
        t = tomlkit.table()
        t.update({"serial": c.serial, "subject_id": c.subject_id, "duration": schema.format_duration(c.duration),
                  "clock": c.clock, "rotate_every": c.rotate_every})
        t.update({k: v for k, v in c.settings.items() if v is not None})
        if c.roles:
            t["roles"] = dict(c.roles)
        cams.append(t)
    if profile.cameras:
        doc.add("camera", cams)
    groups = tomlkit.aot()
    for g in profile.groups:
        t = tomlkit.table()
        t.update({"cameras": g.cameras, "clock": g.clock, "rate_hz": g.rate_hz})
        if g.sync_device:
            t["sync_device"] = g.sync_device
        if g.duration is not None:
            t["duration"] = schema.format_duration(g.duration)
        groups.append(t)
    if profile.groups:
        doc.add("group", groups)
    return tomlkit.dumps(doc)


def save_profile(profile: Profile, path: Path | str) -> None:
    Path(path).write_text(to_toml(profile), encoding="utf-8")
