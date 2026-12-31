"""Camera model descriptor schema `camdesc/1`.

A descriptor is a TOML file. This module holds the closed vocabularies, the validator (issues keyed by the
dotted field path), the `Descriptor` view, inheritance merging, canonical hashing and TOML I/O.

The design names pydantic for validation; camrec validates by hand against the same closed vocabularies so the
schema adds no dependency (tomlkit is already one). Every rule reports `Issue(severity, key, message)`.
"""

from __future__ import annotations

import copy
import fnmatch
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomlkit

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

SCHEMA = "camdesc"
SCHEMA_VERSION = 1
TO_PROBE = "to_probe"
TO_FILL = "to_fill"
PLACEHOLDERS = (TO_PROBE, TO_FILL)

# ---------------------------------------------------------------------------- closed vocabularies

LEVELS = ("L0", "L1", "L2", "L3", "L4")
INFERRED = "inferred"           # caught by a family glob: capped at L2 (§5.7)
PROVISIONAL = "provisional"     # no descriptor: generic dialect preset (§6)
SCOPES = ("record", "sync")
VENDORS = ("basler", "flir", "piopsin")
VENDOR_ALIASES = {"basler": "basler", "basler ag": "basler", "flir": "flir", "teledyne flir": "flir",
                  "flir systems": "flir", "point grey research": "flir", "point grey": "flir"}
INTERFACES = ("usb3", "gige", "gige5", "gige10", "cxp", "network")
EXCLUDED_INTERFACES = ("bcon", "mipi", "gmsl", "cameralink")
ROUTES = ("pylon", "pyspin", "gentl", "piopsin")
FAMILIES = ("ace2", "ace_classic", "dart", "boost", "pulse", "bfs", "bfs_bd2", "oryx", "firefly", "forge", "gs3",
            "cm3", "fl3", "bfly", "piopsin")
DIALECTS = ("basler.ace2", "basler.classic_gige", "basler.classic_usb", "flir.sfnc2", "flir.pgr_legacy",
            "generic.sfnc2", "piopsin")
SCAN_TYPES = ("areascan",)
COLORS = ("mono", "bayer_rg", "bayer_gb", "bayer_gr", "bayer_bg")
SHUTTERS = ("global", "rolling", "global_reset")
PACKING = ("none", "pfnc_lsb", "gev_packed", "legacy_raw")
CONTAINER_BITS = (8, 16, 24)
BINNING_APPLIES = ("pre_debayer", "post_debayer", "mono")
SPEED_GAIN = ("yes", "no", "unknown")
TICK_SOURCES = ("node", "increment", "declared")
LATCH_POINTS = ("exposure_start", "exposure_end", "frame_start_trigger", "selectable", "unknown")
CHUNKS = ("timestamp", "frame_id", "frame_counter", "exposure_time", "gain", "crc", "line_status", "counter_value",
          "trigger_counter", "serial_data")
FRAME_ID_SOURCES = ("chunk_frame_id", "chunk_frame_counter", "block_id")
ID_BITS = (16, 32, 64)
YES_NO_UNKNOWN = ("yes", "no", "unknown")
LINE_STATUS_LATCH = ("exposure_start", "exposure_end", "unknown")
CRC_KINDS = ("sdk_check", "chunk_value_only", "none")
NODE_KEYS = ("exposure_time", "exposure_time_effective", "exposure_mode", "exposure_time_mode", "gain",
             "gain_selector", "black_level", "black_level_enable", "frame_rate", "frame_rate_enable",
             "frame_rate_auto", "resulting_frame_rate", "acquisition_mode", "acquisition_stop_mode",
             "trigger_selector", "trigger_mode", "trigger_source", "trigger_activation", "trigger_delay",
             "trigger_delay_enable", "trigger_overlap", "line_selector", "line_mode", "line_source",
             "line_inverter", "line_format", "line_status_all", "line_filter", "user_output_selector",
             "user_output_value", "counter_selector", "counter_event_source", "counter_value", "counter_duration",
             "counter_reset", "timer_selector", "timer_duration", "timer_trigger_source", "user_set_selector",
             "user_set_load", "user_set_default", "sequencer_mode", "link_throughput_limit",
             "link_throughput_mode", "link_speed", "device_temperature", "test_pattern")
NODE_KINDS = ("float_us", "float_db", "raw_int", "bool", "enum", "cmd")
GAIN_KINDS = ("db", "raw_linear", "raw_log", "raw_inv_log", "table", "unknown")
ENABLE_TYPES = ("bool", "enum")
LINE_DIRECTIONS = ("in", "out", "inout")
LINE_KINDS = ("opto_in", "opto_out", "gpio_open_collector", "gpio_open_drain", "gpio_push_pull", "lvttl",
              "nonisolated_in")
SHARED_WITH = ("none", "vout", "vaux", "uart", "power_in")
OUT_TYPES = ("open_collector", "open_drain", "push_pull")
INPUT_ROLES = ("trigger_in", "ttl_in", "barcode_in")
OUTPUT_ROLES = ("exposure_out", "frame_wait_out", "primary_trigger_out", "user_out")
ROLES = INPUT_ROLES + OUTPUT_ROLES
ACTIVATIONS = ("RisingEdge", "FallingEdge", "AnyEdge", "LevelHigh", "LevelLow")
OVERLAP = ("always", "free_run_only", "configurable", "none", "register_mode14", "unknown")
MISSED = ("ignored_event", "ignored_silent", "delayed", "queued")
AT_LIMIT = ("wrap", "stop", "unknown")
EVENTS = ("trigger_missed", "frame_start", "exposure_end", "buffer_overrun", "event_overrun", "temperature")
LOSS_COUNTERS = ("missed", "failed", "incomplete", "dropped", "lost", "resync", "resend", "failed_packet")
BENCH_STATUS = ("pending", "pass", "fail", "na")
ISSUE_BLOCKS = ("none", "sync", "record")
PROVENANCE_SRC = ("probe", "datasheet", "bench", "user", "inherited", "default")
KINDS = ("model", "unit_overlay")

TOP_LEVEL = ("schema", "schema_version", "id", "revision", "inherits", "abstract", "kind", "meta", "match",
             "identity", "sensor", "roi", "binning", "decimation", "pixel", "timing", "metadata", "nodes",
             "controls", "defaults", "processing", "io", "trigger", "counters", "timers", "events", "transport",
             "baseline", "verify", "provenance", "qualification")

# Fields a non-abstract descriptor needs for the record scope (REC). "to_probe" counts as declared (L1).
REC_FIELDS = ("match.vendor", "match.interfaces", "identity.family", "identity.dialect", "identity.scan_type",
              "identity.color", "sensor.width_px", "sensor.height_px", "pixel.formats", "metadata.frame_id_source",
              "controls.exposure", "controls.gain.kind", "controls.frame_rate.present", "processing.autos_off",
              "transport.buffers", "baseline.user_set")
# Prefixes whose edit demotes the sync scope (SYNC and electrical fields, §3); every other content edit is REC.
SYNC_PREFIXES = ("io", "trigger", "counters", "timers", "events", "identity.shutter", "timing.latch_point",
                 "timing.latch_nodes", "timing.timestamp_bits", "metadata.line_status_latch",
                 "metadata.line_status_delay_frames", "metadata.frame_id_counts_internal_drops")
NOT_CONTENT = ("meta", "provenance", "qualification", "revision")       # excluded from content_hash and demotion

_ID_RE = re.compile(r"^[a-z0-9]+(/[A-Za-z0-9._+-]+)+$")


# ---------------------------------------------------------------------------- issues

@dataclass(frozen=True)
class Issue:
    severity: str       # error | warning | info
    key: str            # dotted field path
    message: str

    def __str__(self) -> str:
        return f"{self.severity}: {self.key}: {self.message}"


# ---------------------------------------------------------------------------- dict helpers

def dotted_get(data: dict, key: str, default: Any = None) -> Any:
    cur: Any = data
    for part in key.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return default
    return cur


def dotted_set(data: dict, key: str, value: Any) -> None:
    parts = key.split(".")
    cur: Any = data
    for i, part in enumerate(parts[:-1]):
        nxt_is_index = parts[i + 1].isdigit()
        if isinstance(cur, list):
            cur = cur[int(part)]
            continue
        if part not in cur or not isinstance(cur[part], (dict, list)):
            cur[part] = [] if nxt_is_index else {}
        cur = cur[part]
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        cur[last] = value


def flatten(data: Any, prefix: str = "") -> dict[str, Any]:
    """Leaf values by dotted path (lists of tables are indexed: io.lines.0.name)."""
    out: dict[str, Any] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            out.update(flatten(v, f"{prefix}{k}."))
    elif isinstance(data, list) and data and all(isinstance(x, dict) for x in data):
        for i, v in enumerate(data):
            out.update(flatten(v, f"{prefix}{i}."))
    else:
        out[prefix[:-1]] = data
    return out


def merge(parent: dict, child: dict) -> dict:
    """Inheritance: the child wins; tables merge key by key, lists and arrays of tables are replaced."""
    out = copy.deepcopy(parent)
    for k, v in child.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def strip_none(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: strip_none(x) for k, x in v.items() if x is not None}
    if isinstance(v, (list, tuple)):
        return [strip_none(x) for x in v if x is not None]
    return v


def is_placeholder(v: Any) -> bool:
    return isinstance(v, str) and v in PLACEHOLDERS


def content_hash(data: dict) -> str:
    """sha256 of the canonical JSON of the resolved descriptor, without meta, provenance and qualification."""
    body = {k: v for k, v in data.items() if k not in NOT_CONTENT and k not in ("inherits", "abstract")}
    return hashlib.sha256(json.dumps(strip_none(body), sort_keys=True, separators=(",", ":"),
                                     default=str).encode()).hexdigest()


def normalise_vendor(name: str) -> str:
    n = (name or "").strip().lower()
    return VENDOR_ALIASES.get(n, n.split()[0] if n else n)


def level_rank(level: str | None) -> int:
    """L0..L4 -> 0..4; inferred ~ L2 (capped), provisional below L1."""
    if level in LEVELS:
        return LEVELS.index(level)
    return {INFERRED: 2, PROVISIONAL: 0}.get(level or "", 0)


def field_scope(key: str) -> str:
    return "sync" if any(key == p or key.startswith(p + ".") for p in SYNC_PREFIXES) else "record"


# ---------------------------------------------------------------------------- TOML I/O

def loads(text: str) -> dict:
    return tomllib.loads(text)


def load_file(path: Path | str) -> dict:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def dumps(data: dict) -> str:
    """TOML text with the header keys (`schema`, `schema_version`, `id`, …) first."""
    data = strip_none(data)
    head = ("schema", "schema_version", "id", "revision", "kind", "inherits", "abstract")
    ordered = {k: data[k] for k in head if k in data}
    ordered.update({k: v for k, v in data.items() if k not in ordered})
    return tomlkit.dumps(ordered)


def dump(data: dict, path: Path | str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(dumps(data), encoding="utf-8", newline="\n")
    tmp.replace(path)
    return path


# ---------------------------------------------------------------------------- the descriptor view

class Section:
    """Attribute access to one table of a descriptor (`d.match.vendor`); missing keys read as None."""

    def __init__(self, data: dict):
        object.__setattr__(self, "_data", data)

    def __getattr__(self, name: str) -> Any:
        v = self._data.get(name)
        return Section(v) if isinstance(v, dict) else v

    def __getitem__(self, name: str) -> Any:
        return self._data[name]

    def get(self, name: str, default: Any = None) -> Any:
        return self._data.get(name, default)

    def to_dict(self) -> dict:
        return copy.deepcopy(self._data)

    def __repr__(self) -> str:
        return f"Section({self._data!r})"


class Descriptor:
    """A resolved descriptor (inheritance applied). `raw` is the file as written."""

    def __init__(self, data: dict, *, raw: dict | None = None, path: Path | None = None, source: str = "builtin"):
        self.data = data
        self.raw = raw if raw is not None else data
        self.path = Path(path) if path is not None else None
        self.source = source            # builtin | lab | user | provisional

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_") or name in ("data", "raw", "path", "source"):
            raise AttributeError(name)
        v = self.data.get(name)
        return Section(v) if isinstance(v, dict) else v

    def __repr__(self) -> str:
        return f"<Descriptor {self.id} rev {self.revision} ({self.source})>"

    @property
    def id(self) -> str:
        return str(self.data.get("id", ""))

    @property
    def revision(self) -> int:
        return int(self.data.get("revision", 0) or 0)

    @property
    def abstract(self) -> bool:
        return bool(self.data.get("abstract", False))

    @property
    def qualification(self) -> dict:
        return copy.deepcopy(self.data.get("qualification") or {})

    def get(self, key: str, default: Any = None) -> Any:
        return dotted_get(self.data, key, default)

    def to_dict(self) -> dict:
        return copy.deepcopy(self.data)

    def content_hash(self) -> str:
        return content_hash(self.data)

    def level(self, scope: str = "record") -> str:
        """The stored qualification level for a scope; without one, L1 if declared validly, else L0."""
        q = (self.data.get("qualification") or {}).get(scope) or {}
        if q.get("level") in LEVELS:
            return q["level"]
        return "L1" if not [i for i in validate_data(self.data) if i.severity == "error"] else "L0"

    def matches_glob(self, model: str) -> bool:
        g = self.get("match.model_glob")
        return isinstance(g, str) and fnmatch.fnmatchcase(model, g)


# ---------------------------------------------------------------------------- validation

def _enum(issues: list[Issue], key: str, value: Any, allowed, required: bool = False) -> None:
    if value is None:
        if required:
            issues.append(Issue("error", key, "required"))
        return
    if is_placeholder(value):
        return
    values = value if isinstance(value, list) else [value]
    for v in values:
        if v not in allowed:
            issues.append(Issue("error", key, f"{v!r} is not one of {', '.join(map(str, allowed))}"))


def _number(issues: list[Issue], key: str, value: Any, lo: float | None = None, hi: float | None = None,
            integer: bool = False) -> None:
    if value is None or is_placeholder(value):
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (integer and not isinstance(value, int)):
        issues.append(Issue("error", key, f"{value!r} is not {'an integer' if integer else 'a number'}"))
        return
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        issues.append(Issue("error", key, f"{value} outside [{lo}, {hi}]"))


def _provenance_ref(data: dict, key: str) -> bool:
    prov = data.get("provenance") or {}
    parts = key.split(".")
    for i in range(len(parts), 0, -1):
        p = prov.get(".".join(parts[:i]))
        if isinstance(p, dict) and (p.get("ref") or p.get("src") in ("datasheet", "bench")):
            return True
    return False


def _validate_lines(data: dict, issues: list[Issue]) -> None:
    lines = dotted_get(data, "io.lines")
    if lines is None:
        return
    if not isinstance(lines, list):
        issues.append(Issue("error", "io.lines", "must be an array of tables ([[io.lines]])"))
        return
    names = set()
    for i, line in enumerate(lines):
        k = f"io.lines.{i}"
        if not isinstance(line, dict):
            issues.append(Issue("error", k, "must be a table"))
            continue
        name = line.get("name")
        if not name:
            issues.append(Issue("error", f"{k}.name", "required"))
        elif name in names:
            issues.append(Issue("error", f"{k}.name", f"duplicate line {name}"))
        names.add(name)
        _enum(issues, f"{k}.direction", line.get("direction"), LINE_DIRECTIONS, required=True)
        _enum(issues, f"{k}.kind", line.get("kind"), LINE_KINDS)
        _enum(issues, f"{k}.shared_with", line.get("shared_with"), SHARED_WITH)
        roles = line.get("allowed_roles") or []
        _enum(issues, f"{k}.allowed_roles", roles, ROLES)
        direction = line.get("direction")
        inp = line.get("in") if isinstance(line.get("in"), dict) else {}
        out = line.get("out") if isinstance(line.get("out"), dict) else {}
        in_roles = [r for r in roles if r in INPUT_ROLES]
        out_roles = [r for r in roles if r in OUTPUT_ROLES]
        if in_roles and direction == "out":
            issues.append(Issue("error", f"{k}.allowed_roles", f"input role(s) {in_roles} on an output-only line"))
        if out_roles and direction == "in":
            issues.append(Issue("error", f"{k}.allowed_roles", f"output role(s) {out_roles} on an input-only line"))
        if in_roles:
            v = inp.get("v_abs_max")
            if v is None:
                issues.append(Issue("error", f"{k}.in.v_abs_max",
                                    f"input role(s) {in_roles} need electrical data: in.v_abs_max is missing "
                                    "(set it from the datasheet, or remove the role)"))
            elif is_placeholder(v):
                issues.append(Issue("warning", f"{k}.in.v_abs_max",
                                    f"{v}: input role(s) {in_roles} stay disabled until it is filled"))
        if out_roles:
            for f in ("type", "pullup_v_max"):
                v = out.get(f)
                if v is None:
                    issues.append(Issue("error", f"{k}.out.{f}",
                                        f"output role(s) {out_roles} need electrical data: out.{f} is missing"))
                elif is_placeholder(v):
                    issues.append(Issue("warning", f"{k}.out.{f}", f"{v}: output roles stay disabled until filled"))
        for f in ("v_low_max", "v_high_min", "v_abs_max", "i_min_ma", "i_max_ma"):
            _number(issues, f"{k}.in.{f}", inp.get(f), 0, 1000)
        lo, hi, ab = inp.get("v_low_max"), inp.get("v_high_min"), inp.get("v_abs_max")
        nums = [x for x in (lo, hi, ab) if isinstance(x, (int, float)) and not isinstance(x, bool)]
        if len(nums) == len([x for x in (lo, hi, ab) if x is not None and not is_placeholder(x)]) and \
                nums != sorted(nums):
            issues.append(Issue("error", f"{k}.in", "needs v_low_max < v_high_min < v_abs_max"))
        _enum(issues, f"{k}.out.type", out.get("type"), OUT_TYPES)
        for f in ("pullup_v_min", "pullup_v_max", "i_max_ma", "internal_pullup_ohm"):
            _number(issues, f"{k}.out.{f}", out.get(f), 0)
        if (inp or out) and not _provenance_ref(data, k) and not is_placeholder(inp.get("v_abs_max")):
            issues.append(Issue("warning", k, "electrical values without a provenance ref (needed for L1)"))


def validate_data(data: dict, *, abstract: bool | None = None) -> list[Issue]:
    """Validate a resolved descriptor (inheritance already applied)."""
    issues: list[Issue] = []
    if not isinstance(data, dict):
        return [Issue("error", "", "not a TOML table")]
    if data.get("schema") != SCHEMA:
        issues.append(Issue("error", "schema", f"must be {SCHEMA!r}"))
    sv = data.get("schema_version")
    if not isinstance(sv, int) or isinstance(sv, bool):
        issues.append(Issue("error", "schema_version", "required integer"))
    elif sv > SCHEMA_VERSION:
        issues.append(Issue("error", "schema_version", f"version {sv} is newer than this camrec supports "
                                                       f"({SCHEMA_VERSION}): update the app"))
    elif sv < 1:
        issues.append(Issue("error", "schema_version", f"version {sv} is not valid"))
    did = data.get("id")
    if not isinstance(did, str) or not _ID_RE.match(did):
        issues.append(Issue("error", "id", 'required: "<vendor>/<slug>"'))
    _number(issues, "revision", data.get("revision"), 0, integer=True)
    _enum(issues, "kind", data.get("kind"), KINDS)
    abstract = bool(data.get("abstract", False)) if abstract is None else abstract
    for k in data:
        if k not in TOP_LEVEL and not str(k).startswith("x_"):
            issues.append(Issue("warning", str(k), "unknown key (kept; extensions use an x_ prefix)"))

    m = data.get("match") or {}
    if not abstract:
        vendor = m.get("vendor")
        _enum(issues, "match.vendor", vendor, VENDORS, required=True)
        model, glob = m.get("model"), m.get("model_glob")
        if (model is None) == (glob is None):
            issues.append(Issue("error", "match.model", "exactly one of match.model or match.model_glob is required"))
        if glob is not None:
            literal = re.split(r"[*?\[]", str(glob))[0]
            if glob.strip() in ("*", "") or len(literal) < 3:
                issues.append(Issue("error", "match.model_glob",
                                    "a family glob needs a literal prefix of at least 3 characters ('*' is "
                                    "forbidden)"))
        ifaces = m.get("interfaces")
        if not ifaces:
            issues.append(Issue("error", "match.interfaces", "required, non-empty"))
        else:
            for i in ifaces:
                if i in EXCLUDED_INTERFACES:
                    issues.append(Issue("error", "match.interfaces", f"{i} cameras are permanently excluded"))
            _enum(issues, "match.interfaces", [i for i in ifaces if i not in EXCLUDED_INTERFACES], INTERFACES)
        if m.get("serials") and data.get("kind") != "unit_overlay":
            issues.append(Issue("error", "match.serials", 'only allowed in kind = "unit_overlay" files'))
    _enum(issues, "match.routes", m.get("routes"), ROUTES)

    _enum(issues, "identity.family", dotted_get(data, "identity.family"), FAMILIES)
    _enum(issues, "identity.dialect", dotted_get(data, "identity.dialect"), DIALECTS)
    scan = dotted_get(data, "identity.scan_type")
    if scan is not None and not is_placeholder(scan) and scan not in SCAN_TYPES:
        issues.append(Issue("error", "identity.scan_type", f"{scan}: only area-scan cameras are supported"))
    _enum(issues, "identity.color", dotted_get(data, "identity.color"), COLORS)
    _enum(issues, "identity.shutter", dotted_get(data, "identity.shutter"), SHUTTERS)

    for k in ("sensor.width_px", "sensor.height_px"):
        _number(issues, k, dotted_get(data, k), 16, 65535, integer=True)
    for k in ("roi.width_inc", "roi.height_inc", "roi.offset_x_inc", "roi.offset_y_inc"):
        _number(issues, k, dotted_get(data, k), 1, integer=True)
    for i, st in enumerate(dotted_get(data, "binning.stages") or []):
        _enum(issues, f"binning.stages.{i}.speed_gain", st.get("speed_gain"), SPEED_GAIN)
        _enum(issues, f"binning.stages.{i}.applies", st.get("applies"), BINNING_APPLIES)

    formats = dotted_get(data, "pixel.formats")
    if formats is not None and not is_placeholder(formats):
        if not isinstance(formats, list):
            issues.append(Issue("error", "pixel.formats", "must be an array of tables ([[pixel.formats]])"))
        else:
            for i, f in enumerate(formats):
                _enum(issues, f"pixel.formats.{i}.packing", f.get("packing"), PACKING, required=True)
                _enum(issues, f"pixel.formats.{i}.container_bits", f.get("container_bits"), CONTAINER_BITS)
                sb, cb = f.get("significant_bits"), f.get("container_bits")
                if isinstance(sb, int) and isinstance(cb, int) and sb > cb:
                    issues.append(Issue("error", f"pixel.formats.{i}.significant_bits", "exceeds container_bits"))
            if not any(f.get("pfnc") == "Mono8" for f in formats if isinstance(f, dict)):
                issues.append(Issue("error", "pixel.formats", "Mono8 must be present (Phase 1 records Mono8)"))

    _number(issues, "timing.tick_hz", dotted_get(data, "timing.tick_hz"), 1e6, 1e10)
    _enum(issues, "timing.tick_source", dotted_get(data, "timing.tick_source"), TICK_SOURCES)
    if dotted_get(data, "timing.tick_source") == "declared" and not _provenance_ref(data, "timing.tick_hz"):
        issues.append(Issue("error", "timing.tick_hz", 'tick_source = "declared" needs a provenance ref'))
    _enum(issues, "timing.latch_point", dotted_get(data, "timing.latch_point"), LATCH_POINTS)
    _enum(issues, "timing.timestamp_bits", dotted_get(data, "timing.timestamp_bits"), (32, 64))
    chunks = dotted_get(data, "metadata.chunks") or {}
    _enum(issues, "metadata.chunks", list(chunks), CHUNKS)
    for name, c in chunks.items():
        if not isinstance(c, dict) or not c.get("selector") or not c.get("data_node"):
            issues.append(Issue("error", f"metadata.chunks.{name}", "needs selector and data_node"))
    _enum(issues, "metadata.frame_id_source", dotted_get(data, "metadata.frame_id_source"), FRAME_ID_SOURCES)
    _enum(issues, "metadata.frame_id_bits", dotted_get(data, "metadata.frame_id_bits"), ID_BITS)
    _enum(issues, "metadata.block_id_bits", dotted_get(data, "metadata.block_id_bits"), ID_BITS)
    _enum(issues, "metadata.frame_id_counts_internal_drops",
          dotted_get(data, "metadata.frame_id_counts_internal_drops"), YES_NO_UNKNOWN)
    _enum(issues, "metadata.line_status_latch", dotted_get(data, "metadata.line_status_latch"), LINE_STATUS_LATCH)
    _enum(issues, "metadata.crc_kind", dotted_get(data, "metadata.crc_kind"), CRC_KINDS)

    nodes = data.get("nodes") or {}
    for name, n in nodes.items():
        if name == "resolved":
            continue
        if name not in NODE_KEYS and not (isinstance(n, dict) and n.get("custom")):
            issues.append(Issue("error", f"nodes.{name}", "not in the logical node vocabulary (use custom = true)"))
        if isinstance(n, dict):
            _enum(issues, f"nodes.{name}.kind", n.get("kind"), NODE_KINDS)
    gain = dotted_get(data, "controls.gain") or {}
    kind = gain.get("kind")
    _enum(issues, "controls.gain.kind", kind, GAIN_KINDS)
    for need, fld in (("raw_linear", "k"), ("raw_log", "ref"), ("raw_inv_log", "n")):
        if kind == need and gain.get(fld) is None:
            issues.append(Issue("error", f"controls.gain.{fld}", f"gain kind {need} needs {fld}"))
    if kind == "table" and len(gain.get("table") or []) < 2:
        issues.append(Issue("error", "controls.gain.table", "needs at least 2 points"))
    exp = dotted_get(data, "controls.exposure") or {}
    lo, hi = exp.get("min_us"), exp.get("max_us")
    if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo >= hi:
        issues.append(Issue("error", "controls.exposure", "min_us must be < max_us"))
    _enum(issues, "controls.frame_rate.enable_type", dotted_get(data, "controls.frame_rate.enable_type"),
          ENABLE_TYPES)

    for i, a in enumerate(dotted_get(data, "processing.autos_off") or []):
        if not isinstance(a, dict) or not a.get("node") or a.get("off_value") is None:
            issues.append(Issue("error", f"processing.autos_off.{i}", "needs node and off_value"))
    for i, a in enumerate(dotted_get(data, "processing.neutral") or []):
        if not isinstance(a, dict) or not a.get("node") or "value" not in a:
            issues.append(Issue("error", f"processing.neutral.{i}", "needs node and value"))

    _validate_lines(data, issues)

    _enum(issues, "trigger.activations", dotted_get(data, "trigger.activations"), ACTIVATIONS)
    _enum(issues, "trigger.overlap", dotted_get(data, "trigger.overlap"), OVERLAP)
    _enum(issues, "trigger.missed_behaviour", dotted_get(data, "trigger.missed_behaviour"), MISSED)
    _enum(issues, "counters.at_limit", dotted_get(data, "counters.at_limit"), AT_LIMIT)
    _enum(issues, "counters.counts_ignored_edges", dotted_get(data, "counters.counts_ignored_edges"), YES_NO_UNKNOWN)
    first_counter = dotted_get(data, "counters.first_value_after_reset")
    if first_counter is not None and (not isinstance(first_counter, int) or first_counter < 0):
        issues.append(Issue("error", "counters.first_value_after_reset", "must be a nonnegative integer"))
    _enum(issues, "events.map", list((dotted_get(data, "events.map") or {}).keys()), EVENTS)
    _enum(issues, "transport.loss_counters", list((dotted_get(data, "transport.loss_counters") or {}).keys()),
          LOSS_COUNTERS)
    mode = dotted_get(data, "transport.buffers.handling_mode")
    if isinstance(mode, str) and mode.startswith("Newest"):
        issues.append(Issue("error", "transport.buffers.handling_mode", f"{mode}: frames would be dropped silently "
                                                                        "(OldestFirst is required)"))
    for i, b in enumerate(dotted_get(data, "verify.bench") or []):
        _enum(issues, f"verify.bench.{i}.status", b.get("status"), BENCH_STATUS)
    for i, b in enumerate(dotted_get(data, "verify.known_issues") or []):
        _enum(issues, f"verify.known_issues.{i}.blocks", b.get("blocks"), ISSUE_BLOCKS)
    for key, p in (data.get("provenance") or {}).items():
        if isinstance(p, dict):
            _enum(issues, f"provenance.{key}", p.get("src"), PROVENANCE_SRC)
    for scope, q in (data.get("qualification") or {}).items():
        if scope not in SCOPES:
            issues.append(Issue("error", f"qualification.{scope}", f"scope must be one of {SCOPES}"))
        elif isinstance(q, dict):
            _enum(issues, f"qualification.{scope}.level", q.get("level"), LEVELS)

    if not abstract and data.get("kind") != "unit_overlay":
        for key in REC_FIELDS:
            if dotted_get(data, key) is None:
                issues.append(Issue("error", key, "required for the record scope (fill it, or 'to_probe')"))
    return issues
