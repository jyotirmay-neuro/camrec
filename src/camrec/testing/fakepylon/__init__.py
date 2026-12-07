"""A stand-in for `pypylon` that drives code written against pylon without a camera.

It implements the surface the v5.4 recorder uses (and the Basler driver will use): TlFactory, InstantCamera,
GenICam-style nodes, grab results with chunk data, removal callbacks and stream statistics. Frames are a pure
function of (seed, frame_id), so recordings are reproducible bit for bit.

    with fakepylon.installed([FakeCameraSpec(serial="FAKE0001", width=32, height=24)]) as pylon:
        ...                       # `from pypylon import pylon` now returns this fake

`install()` / `uninstall()` do the same without a context manager (used by the v5.4 runner's child process).

`bound(devices)` returns a private `pylon` module over existing fake devices instead (the fake driver's, so
both routes see the same cameras and faults); it is what `camrec.drivers.basler` runs on when a fake rig asks
for the pylon route (`CAMREC_FAKE_ROUTE=pylon`). It touches neither `sys.modules` nor the global registry.
"""

from __future__ import annotations

import contextlib
import os
import sys
import types
from collections.abc import Callable, Iterable, Iterator, Mapping

from camrec.testing.device import FakeDevice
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


CRASH_EXIT_CODE = 70


def bound(devices: Callable[[], Iterable[FakeDevice]]) -> types.ModuleType:
    """A `pylon` module whose TlFactory lists `devices()` (Basler ones that are present)."""
    mod = types.ModuleType("pypylon.pylon")
    mod.__dict__.update({k: v for k, v in vars(pylon).items() if not k.startswith("__")})
    mod.__version__ = FAKE_VERSION

    class TlFactory(pylon.TlFactory):
        _instance = None

        def EnumerateDevices(self):  # noqa: N802
            return [pylon.DeviceInfo(d) for d in devices() if d.spec.vendor == "basler" and d.present()]

    class InstantCamera(pylon.InstantCamera):
        # a free-running camera: frames flow while grabbing (the v5.4 runner meters them with the gate instead)
        def StartGrabbing(self, *args):  # noqa: N802
            super().StartGrabbing(*args)
            self.fake.gate.open()

        def StopGrabbing(self):  # noqa: N802
            if self.fake is not None:
                self.fake.gate.close()
            super().StopGrabbing()

        def RetrieveResult(self, timeout_ms, handling=pylon.TimeoutHandling_ThrowException):  # noqa: N802
            dev = self.fake
            crash = dev.faults.crash_after_frames
            if crash is not None and dev.total_delivered >= crash:
                sys.stdout.flush()
                sys.stderr.flush()
                os._exit(CRASH_EXIT_CODE)        # a crash: no cleanup, exactly what recovery must handle
            return super().RetrieveResult(timeout_ms, handling)

    mod.SIMULATED_CLOCK = any(d.clock != "real" for d in devices())
    mod.TlFactory = TlFactory
    mod.InstantCamera = InstantCamera
    return mod
