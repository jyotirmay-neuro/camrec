"""Free disk space, with a test override from the fake rig (`CAMREC_FAKE_RIG` -> disk_free.json).

Every disk-space decision in camrec (pre-flight, the disk-reserve stop, the writer's disk-full handling) reads
free space through this module, so a fake rig can make the disk "fill up" without touching a real disk.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from collections.abc import Mapping
from pathlib import Path


def _override_file(env: Mapping[str, str]) -> Path | None:
    rig = env.get("CAMREC_FAKE_RIG")
    return Path(rig).parent / "disk_free.json" if rig else None


class FreeSpaceProbe:
    """Reads free bytes for `path`. With a fake rig override that is a list, each read consumes one value
    (the last value repeats)."""

    def __init__(self, path: Path | str, env: Mapping[str, str] | None = None):
        self.path = Path(path)
        self.env = os.environ if env is None else env
        self._index = 0
        self._lock = threading.Lock()

    def read(self) -> int:
        f = _override_file(self.env)
        if f is not None and f.exists():
            value = json.loads(f.read_text(encoding="utf-8"))["bytes"]
            if isinstance(value, list):
                with self._lock:
                    i = min(self._index, len(value) - 1)
                    self._index += 1
                return int(value[i])
            return int(value)
        probe = self.path
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        return shutil.disk_usage(probe).free


_default_probes: dict[tuple[str, str | None], FreeSpaceProbe] = {}
_probes_lock = threading.Lock()


def free_bytes(path: Path | str, env: Mapping[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    key = (str(Path(path)), env.get("CAMREC_FAKE_RIG"))
    with _probes_lock:
        probe = _default_probes.get(key)
        if probe is None:
            probe = _default_probes[key] = FreeSpaceProbe(path, env)
    return probe.read()
