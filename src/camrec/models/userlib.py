"""The user's own camera model library (design §8, §9): descriptors made from a probe, edited, qualified.

Every content edit bumps `revision`. Editing a REC field drops the record qualification to L1; editing a SYNC
or electrical field drops the sync qualification to L1 (design §6 "demotion"). `meta`, `provenance` and
`qualification` are not content.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from camrec.models import schema
from camrec.models.library import Library, user_models_dir
from camrec.models.match import GENERIC_DIALECT
from camrec.models.schema import Descriptor

# probe field -> descriptor key, copied into a new descriptor
_FROM_PROBE = ("sensor.width_px", "sensor.height_px", "controls.exposure.min_us", "controls.exposure.max_us",
               "controls.gain.min", "controls.gain.max", "roi.width_inc", "roi.height_inc", "roi.offset_x_inc",
               "roi.offset_y_inc")


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def file_name(did: str) -> str:
    return did.replace("/", "__") + ".toml"


class UserLibrary:
    def __init__(self, root: Path | str | None = None):
        self.root = Path(root) if root is not None else user_models_dir()
        self.root.mkdir(parents=True, exist_ok=True)

    def library(self) -> Library:
        return Library(paths=[self.root])

    # -- reading
    def ids(self) -> list[str]:
        return [e.id for e in self.library().entries if e.source == "user"]

    def path(self, did: str) -> Path:
        return self.library().path(did, "user")

    def raw(self, did: str) -> dict:
        return schema.load_file(self.path(did))

    def get(self, did: str) -> Descriptor:
        return self.library().get(did, "user")

    # -- writing
    def save(self, raw: dict, path: Path | None = None) -> Descriptor:
        did = raw["id"]
        try:
            path = path or self.path(did)
        except KeyError:
            path = self.root / file_name(did)
        schema.dump(raw, path)
        return self.get(did)

    def add(self, raw: dict) -> Descriptor:
        if raw.get("id") in self.ids():
            raise ValueError(f"{raw['id']} is already in the user library")
        return self.save(raw, self.root / file_name(raw["id"]))

    def add_from_probe(self, serial: str, env: Mapping[str, str] | None = None, id: str | None = None,  # noqa: A002
                       active: bool = False, library: Library | None = None) -> Descriptor:
        """A new descriptor for the connected camera: the matched dialect plus what the camera reports (L1)."""
        from camrec.models.probe import probe
        res = probe(serial, env=env, active=active, library=library)
        info, d = res.info, res.match.descriptor
        parent = d.data.get("inherits") if res.match.kind != "provisional" else GENERIC_DIALECT
        vendor = schema.normalise_vendor(info.vendor)
        did = id or f"{vendor}/{info.model}"
        raw: dict[str, Any] = {
            "schema": schema.SCHEMA, "schema_version": schema.SCHEMA_VERSION, "id": did, "revision": 1,
            "inherits": parent or GENERIC_DIALECT,
            "meta": {"title": f"{info.vendor} {info.model}", "notes": f"Made from a probe of serial {serial}."},
            "match": {"vendor": vendor, "model": info.model, "interfaces": [info.interface]},
            "identity": {"scan_type": info.scan_type},
        }
        prov: dict[str, Any] = {}
        for key in _FROM_PROBE:
            v = res.fields.get(key)
            if v is not None:
                schema.dotted_set(raw, key, v)
                prov[key] = {"src": "probe", "ref": f"serial {serial}, {_today()}"}
        selectors = set(res.fields.get("metadata.chunk_selectors") or [])
        chunks = d.get("metadata.chunks") or {}
        kept = {k: v for k, v in chunks.items() if isinstance(v, dict) and v.get("selector") in selectors}
        if kept != chunks:
            raw.setdefault("metadata", {})["chunks"] = kept
        raw["provenance"] = prov
        return self.add(raw)

    def set_qualification(self, did: str, scope: str, level: str, record: Mapping[str, Any] | None = None) -> Descriptor:
        if level not in schema.LEVELS:
            raise ValueError(f"level must be one of {schema.LEVELS}")
        raw = self.raw(did)
        q = raw.setdefault("qualification", {})
        q[scope] = {"date": _today(), **dict(record or {}), "level": level}
        return self.save(raw)

    def edit(self, did: str, changes: Mapping[str, Any]) -> Descriptor:
        """Set dotted keys; bump the revision; demote the scopes the edit touches."""
        raw = self.raw(did)
        before = copy.deepcopy(raw)
        scopes = set()
        for key, value in changes.items():
            schema.dotted_set(raw, key, value)
            if key.split(".")[0] not in schema.NOT_CONTENT:
                scopes.add(schema.field_scope(key))
        if schema.content_hash(raw) == schema.content_hash(before):
            return self.get(did)
        raw["revision"] = int(raw.get("revision", 0) or 0) + 1
        q = raw.get("qualification") or {}
        for scope in scopes:
            cur = (q.get(scope) or {}).get("level")
            if cur and schema.level_rank(cur) > schema.level_rank("L1"):
                q[scope] = {**q[scope], "level": "L1", "demoted": f"edited on {_today()} (was {cur})"}
        if q:
            raw["qualification"] = q
        return self.save(raw)

    def remove(self, did: str) -> None:
        self.path(did).unlink()
