"""Camera drivers (vendor frontends). See `camrec.drivers.base` for the contract.

`get_driver(vendor, env)` picks the driver for a session:

- a fake rig (`CAMREC_FAKE_RIG`): the fake driver; with `CAMREC_FAKE_ROUTE=pylon` Basler cameras go through the
  real Basler driver over fakepylon instead (same fake devices, faults and control channel);
- otherwise the Basler native driver (pypylon). Other hardware drivers are not available yet.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from camrec.drivers.base import CameraDriver

FAKE_ROUTE_VAR = "CAMREC_FAKE_ROUTE"


def get_driver(vendor: str, env: Mapping[str, str] | None = None) -> CameraDriver:
    env = os.environ if env is None else env
    if env.get("CAMREC_FAKE_RIG"):
        from camrec.drivers.fake import FakeDriver
        fake = FakeDriver(env=env)
        if vendor == "basler" and env.get(FAKE_ROUTE_VAR) == "pylon":
            from camrec.drivers.basler import BaslerDriver
            from camrec.testing import fakepylon
            return BaslerDriver(pylon=fakepylon.bound(fake.devices))
        return fake
    if vendor == "basler":
        from camrec.drivers.basler import BaslerDriver
        return BaslerDriver()
    if vendor == "flir":
        raise NotImplementedError("FLIR camera recording is not available in camrec 0.1; no FLIR hardware driver is included")
    raise NotImplementedError(f"no native camera driver is available for vendor {vendor!r}")
