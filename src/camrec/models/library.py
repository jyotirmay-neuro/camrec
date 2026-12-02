"""Where descriptors live and how inheritance is resolved (design §8).

Sources, in precedence order: user > lab > built-in.
- built-in: `camrec/resources/camera_models/<vendor>/{*.toml,_dialect/*.toml,_family/*.toml}` (read-only);
- lab: read-only shared folders (setting `camera_library_paths`);
- user: `<data_dir>/camera_models/` (plus `units/` for serial overlays).

A descriptor's id is its `id` key; `inherits` names another id, resolved child-wins (lists are replaced).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import camrec.resources
from camrec.drivers.base import DeviceInfo
from camrec.models import schema
from camrec.models.schema import Descriptor, Issue

BUILTIN_ROOT = Path(camrec.resources.__file__).resolve().parent / "camera_models"
SOURCE_RANK = {"builtin": 1, "lab": 2, "user": 3}
SOURCE_LABEL = {"builtin": "built-in", "lab": "lab", "user": "user", "provisional": "provisional"}
MAX_INHERIT_DEPTH = 8


def user_models_dir() -> Path:
    from camrec.paths import data_dir
    return data_dir() / "camera_models"


@dataclass
class Entry:
    id: str
    source: str
    path: Path
    raw: dict


def _scan(root: Path, source: str) -> tuple[list[Entry], list[tuple[Path, str]]]:
    entries, errors = [], []
    if not root.is_dir():
        return entries, errors
    for p in sorted(root.rglob("*.toml")):
        if any(part.endswith(".evidence") for part in p.parts):
            continue
        try:
            raw = schema.load_file(p)
        except Exception as exc:  # noqa: BLE001 - a broken file never hides the others
            errors.append((p, f"TOML: {exc}"))
            continue
        did = raw.get("id")
        if not isinstance(did, str) or not did:
            errors.append((p, "no id"))
            continue
        entries.append(Entry(did, source, p, raw))
    return entries, errors


class Library:
    """Every descriptor camrec can see. `paths` are user folders (default: the user library); built-ins are always
    included unless `include_builtin=False`."""

    def __init__(self, paths: list[Path | str] | None = None, lab_paths: list[Path | str] | None = None,
                 include_builtin: bool = True):
        self.user_paths = [Path(p) for p in (paths if paths is not None else [user_models_dir()])]
        self.lab_paths = [Path(p) for p in (lab_paths or [])]
        self.include_builtin = include_builtin
        self.reload()

    def reload(self) -> None:
        self.entries: list[Entry] = []
        self.load_errors: list[tuple[Path, str]] = []
        roots = ([(BUILTIN_ROOT, "builtin")] if self.include_builtin else []) + \
            [(p, "lab") for p in self.lab_paths] + [(p, "user") for p in self.user_paths]
        for root, source in roots:
            e, err = _scan(root, source)
            self.entries += e
            self.load_errors += err

    # -- lookup
    def ids(self, include_abstract: bool = True) -> list[str]:
        return sorted({e.id for e in self.entries if include_abstract or not e.raw.get("abstract")})

    def _best_entry(self, did: str, source: str | None = None) -> Entry | None:
        found = [e for e in self.entries if e.id == did and (source is None or e.source == source)]
        if not found:
            return None
        return max(found, key=lambda e: (SOURCE_RANK.get(e.source, 0), int(e.raw.get("revision", 0) or 0)))

    def resolve(self, raw: dict, *, source: str = "user", path: Path | None = None,
                issues: list[Issue] | None = None) -> Descriptor:
        """Apply the `inherits` chain to a raw descriptor."""
        chain, cur, seen = [raw], raw, {raw.get("id")}
        for _ in range(MAX_INHERIT_DEPTH):
            parent_id = cur.get("inherits")
            if not parent_id:
                break
            if parent_id in seen:
                if issues is not None:
                    issues.append(Issue("error", "inherits", f"inheritance cycle through {parent_id}"))
                break
            parent = self._best_entry(parent_id)
            if parent is None:
                if issues is not None:
                    issues.append(Issue("error", "inherits", f"unknown parent descriptor {parent_id!r}"))
                break
            seen.add(parent_id)
            chain.append(parent.raw)
            cur = parent.raw
        data: dict = {}
        for layer in reversed(chain):
            data = schema.merge(data, layer)
        # the leaf's own identity and qualification are never inherited
        for k in ("id", "revision", "abstract", "kind", "inherits", "qualification"):
            if k in raw:
                data[k] = schema.merge({}, {k: raw[k]})[k]
            else:
                data.pop(k, None)
        return Descriptor(data, raw=raw, path=path, source=source)

    def get(self, did: str, source: str | None = None) -> Descriptor:
        e = self._best_entry(did, source)
        if e is None:
            raise KeyError(f"no camera model descriptor {did!r}")
        return self.resolve(e.raw, source=e.source, path=e.path)

    def descriptors(self, include_abstract: bool = False) -> list[Descriptor]:
        return [self.resolve(e.raw, source=e.source, path=e.path) for e in self.entries
                if include_abstract or not e.raw.get("abstract")]

    def path(self, did: str, source: str | None = None) -> Path:
        e = self._best_entry(did, source)
        if e is None:
            raise KeyError(f"no camera model descriptor {did!r}")
        return e.path

    def match(self, info: DeviceInfo, route: str | None = None):
        from camrec.models.match import match
        return match(self, info, route=route)

    def validate_file(self, path: Path | str) -> list[Issue]:
        path = Path(path)
        try:
            raw = schema.load_file(path)
        except FileNotFoundError:
            return [Issue("error", "", f"{path}: file not found")]
        except Exception as exc:  # noqa: BLE001
            return [Issue("error", "", f"TOML: {exc}")]
        issues: list[Issue] = []
        d = self.resolve(raw, path=path, issues=issues)
        return issues + schema.validate_data(d.data, abstract=bool(raw.get("abstract", False)))


# ---------------------------------------------------------------------------- module-level helpers

_builtin: Library | None = None


def builtin_library() -> Library:
    global _builtin
    if _builtin is None:
        _builtin = Library(paths=[])
    return _builtin


def builtin_ids() -> list[str]:
    return builtin_library().ids()


def builtin_path(did: str) -> Path:
    return builtin_library().path(did, "builtin")


def load(did_or_path: str | Path) -> Descriptor:
    """A descriptor by id (built-in or user library) or by file path, inheritance resolved."""
    p = Path(did_or_path)
    if p.suffix == ".toml" and p.is_file():
        lib = Library(paths=[p.parent])
        return lib.resolve(schema.load_file(p), source="user", path=p)
    try:
        return builtin_library().get(str(did_or_path))
    except KeyError:
        return Library().get(str(did_or_path))


def validate(path: Path | str) -> list[Issue]:
    """Issues of one descriptor file; its parents are looked up in its own folder, the user library and the
    built-ins."""
    p = Path(path)
    return Library(paths=[p.parent, user_models_dir()]).validate_file(p)
