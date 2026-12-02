"""A stand-in for `pypylon` that drives code written against pylon without a camera.

It implements the surface the v5.4 recorder uses (and the Basler driver will use): TlFactory, InstantCamera,
GenICam-style nodes, grab results with chunk data, removal callbacks and stream statistics. Frames are a pure
function of (seed, frame_id), so recordings are reproducible bit for bit.

    with fakepylon.installed([FakeCameraSpec(serial="FAKE0001", width=32, height=24)]) as pylon:
        ...                       # `from pypylon import pylon` now returns this fake

`install()` / `uninstall()` do the same without a context manager (used by the v5.4 runner's child process).
"""

from __future__ import annotations

import contextlib
import sys
import types
from collections.abc import Iterable, Iterator, Mapping

from camrec.testing.fakepylon import pylon
from camrec.testing.specs import FakeCameraSpec, FaultPlan

FAKE_VERSION = "26.8.0+camrec.fake"
_saved: list[dict[str, types.ModuleType | None]] = []


def install(cameras: Iterable[FakeCameraSpec], faults: Mapping[str, FaultPlan] | None = None,
            placeholder_nodes: bool = True, clock: str = "virtual") -> types.ModuleType:
    """Register fake cameras and make `import pypylon` return the fake. Returns the fake `pylon` module."""
    pylon.configure(list(cameras), dict(faults or {}), placeholder_nodes=placeholder_nodes, clock=clock)
    pkg = types.ModuleType("pypylon")
    pkg.__dict__.update({"pylon": pylon, "__version__": FAKE_VERSION, "__path__": []})
    _saved.append({name: sys.modules.get(name) for name in ("pypylon", "pypylon.pylon")})
    sys.modules["pypylon"] = pkg
    sys.modules["pypylon.pylon"] = pylon
    return pylon


def uninstall() -> None:
    saved = _saved.pop()
    for name, module in saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module
    pylon.configure([], {})


@contextlib.contextmanager
def installed(cameras: Iterable[FakeCameraSpec], faults: Mapping[str, FaultPlan] | None = None,
              placeholder_nodes: bool = True, clock: str = "virtual") -> Iterator[types.ModuleType]:
    module = install(cameras, faults, placeholder_nodes=placeholder_nodes, clock=clock)
    try:
        yield module
    finally:
        uninstall()
