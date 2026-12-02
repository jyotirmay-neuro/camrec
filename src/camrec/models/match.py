"""Which descriptor describes a connected camera (design §5, §6).

1. Filter: vendor (normalised), exact model or glob, firmware range, interface, route, serial (overlays only).
2. Score, compared lexicographically:
   (exact_model, glob_literal_chars, firmware_declared, firmware_narrowness, interfaces_constrained,
    source_rank, record_level, revision)
3. Pick the best model descriptor, then apply the matching unit overlay.
4. An exact tie is an error (`AmbiguousMatch`), never a silent pick.
5. A family glob is capped at L2 and reported as "inferred"; no match at all gives a "provisional" descriptor
   built from the generic dialect preset.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from camrec.drivers.base import DeviceInfo
from camrec.errors import AmbiguousMatch
from camrec.models import schema
from camrec.models.schema import INFERRED, PROVISIONAL, Descriptor

GENERIC_DIALECT = "generic/_dialect/sfnc2"


@dataclass
class Candidate:
    descriptor: Descriptor
    score: tuple | None = None
    reason: str = ""            # why it was rejected (empty when it is a candidate)


@dataclass
class Match:
    descriptor: Descriptor
    kind: str                   # exact | glob | provisional
    level_record: str
    level_sync: str
    candidates: list[Candidate] = field(default_factory=list)
    rejected: list[Candidate] = field(default_factory=list)
    overlay: Descriptor | None = None
    note: str = ""

    def level(self, scope: str) -> str:
        return self.level_record if scope == "record" else self.level_sync

    def explain(self) -> str:
        from camrec.models.library import SOURCE_LABEL
        d = self.descriptor
        lines = [f"Using {d.id} rev {d.revision} ({SOURCE_LABEL.get(d.source, d.source)}, {self.kind}; record "
                 f"{self.level_record}, sync {self.level_sync})."]
        if self.note:
            lines.append(self.note)
        for c in self.candidates:
            if c.descriptor is d:
                continue
            o = c.descriptor
            lines.append(f"  also matched: {o.id} rev {o.revision} ({SOURCE_LABEL.get(o.source, o.source)}), "
                         f"score {c.score}")
            if o.id == d.id or (c.score and self.candidates and c.score[:5] == self.candidates[0].score[:5]):
                lines.append(f"  -> overrides {SOURCE_LABEL.get(o.source, o.source)} {o.id} rev {o.revision} "
                             f"({o.level('record')}) at equal specificity")
        for c in self.rejected:
            lines.append(f"  rejected: {c.descriptor.id} ({SOURCE_LABEL.get(c.descriptor.source, '')}): {c.reason}")
        if self.overlay is not None:
            lines.append(f"  unit overlay: {self.overlay.id} rev {self.overlay.revision}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------- firmware ranges

def _version(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", text or ""))


def firmware_in_range(firmware: str, spec: str | None) -> tuple[bool, int]:
    """(in range, number of bounds). `spec` like ">=1908.0.165.0, <2000"; a spec without an operator is an exact
    string match."""
    if not spec or schema.is_placeholder(spec):
        return True, 0
    bounds = [b.strip() for b in str(spec).split(",") if b.strip()]
    have = _version(firmware)
    for b in bounds:
        m = re.match(r"^(>=|<=|==|!=|>|<)\s*(.+)$", b)
        if not m:
            if firmware != b:
                return False, len(bounds)
            continue
        op, val = m.groups()
        want = _version(val)
        if not have or not want:
            ok = (firmware == val) if op == "==" else (firmware != val) if op == "!=" else False
        else:
            ok = {">=": have >= want, "<=": have <= want, ">": have > want, "<": have < want,
                  "==": have == want, "!=": have != want}[op]
        if not ok:
            return False, len(bounds)
    return True, len(bounds)


# ---------------------------------------------------------------------------- matching

def _filter(d: Descriptor, info: DeviceInfo, route: str | None) -> str:
    """'' when `d` describes the camera, else the rejection reason."""
    m = d.data.get("match") or {}
    if schema.normalise_vendor(str(m.get("vendor", ""))) != schema.normalise_vendor(info.vendor):
        return f"vendor {m.get('vendor')} != {info.vendor}"
    if m.get("model") is not None:
        if m["model"] != info.model:
            return f"model {m['model']} != {info.model}"
    elif not d.matches_glob(info.model):
        return f"model {info.model} does not match {m.get('model_glob')}"
    ok, _n = firmware_in_range(info.firmware, m.get("firmware"))
    if not ok:
        return f"firmware {info.firmware} not in {m.get('firmware')}"
    ifaces = m.get("interfaces") or []
    if ifaces and info.interface not in ifaces and info.interface != "emulated":
        return f"interface {info.interface} not in {ifaces}"
    routes = m.get("routes")
    if route and route != "fake" and routes and route not in routes:     # the fake rig stands in for any route
        return f"route {route} not in {routes}"
    serials = m.get("serials") or []
    if d.data.get("kind") == "unit_overlay" and info.serial not in serials:
        return f"serial {info.serial} not in this overlay"
    return ""


def _score(d: Descriptor, info: DeviceInfo) -> tuple:
    from camrec.models.library import SOURCE_RANK
    m = d.data.get("match") or {}
    exact = 1 if m.get("model") is not None else 0
    glob = str(m.get("model_glob") or "")
    literal = len(re.sub(r"[*?\[\]]", "", glob)) if not exact else 0
    _ok, bounds = firmware_in_range(info.firmware, m.get("firmware"))
    ifaces = m.get("interfaces") or schema.INTERFACES
    return (exact, literal, int(bounds > 0), bounds, -len(ifaces), SOURCE_RANK.get(d.source, 0),
            schema.level_rank(d.level("record")), d.revision)


def provisional(lib, info: DeviceInfo, note: str = "") -> Match:
    """No descriptor: the generic dialect preset, marked provisional for both scopes (design §6)."""
    try:
        base = lib.get(GENERIC_DIALECT).to_dict()
    except KeyError:
        base = {}
    data = schema.merge(base, {
        "schema": schema.SCHEMA, "schema_version": schema.SCHEMA_VERSION,
        "id": f"{schema.normalise_vendor(info.vendor)}/{re.sub(r'[^A-Za-z0-9._+-]', '_', info.model) or 'unknown'}",
        "revision": 0, "abstract": False, "inherits": GENERIC_DIALECT,
        "match": {"vendor": schema.normalise_vendor(info.vendor), "model": info.model,
                  "interfaces": [info.interface]},
        "identity": {"scan_type": info.scan_type},
        "meta": {"title": f"{info.vendor} {info.model} (provisional)",
                 "notes": "No descriptor in the library: generic preset, values from the camera."},
    })
    d = Descriptor(data, path=None, source="provisional")
    return Match(d, "provisional", PROVISIONAL, PROVISIONAL, note=note or
                 f"No descriptor for {info.vendor} {info.model}: recording provisionally (generic preset). "
                 "Add it to the library to qualify it.")


def match(lib, info: DeviceInfo, route: str | None = None) -> Match:
    models, overlays, rejected = [], [], []
    for d in lib.descriptors(include_abstract=False):
        why = _filter(d, info, route)
        if why:
            rejected.append(Candidate(d, reason=why))
        elif d.data.get("kind") == "unit_overlay":
            overlays.append(d)
        else:
            models.append(Candidate(d, _score(d, info)))
    if not models:
        m = provisional(lib, info)
        m.rejected = rejected
        return m
    models.sort(key=lambda c: c.score, reverse=True)
    best = models[0]
    ties = [c for c in models[1:] if c.score == best.score]
    if ties:
        paths = ", ".join(str(c.descriptor.path or c.descriptor.id) for c in [best, *ties])
        raise AmbiguousMatch(f"{info.vendor} {info.model} (serial {info.serial}) matches several descriptors "
                             f"equally well: {paths}. Remove one, or make one more specific.")
    d = best.descriptor
    kind = "exact" if best.score[0] else "glob"
    if kind == "glob":
        level_record = level_sync = INFERRED        # a family glob is never qualified for an unseen model
    else:
        level_record, level_sync = d.level("record"), d.level("sync")
    overlay = None
    if overlays:
        overlay = max(overlays, key=lambda o: _score(o, info))
        merged = schema.merge(d.data, {k: v for k, v in overlay.data.items()
                                       if k not in ("id", "revision", "kind", "match", "inherits", "abstract")})
        d = Descriptor(merged, raw=d.raw, path=d.path, source=d.source)
    return Match(d, kind, level_record, level_sync, candidates=models, rejected=rejected, overlay=overlay)
