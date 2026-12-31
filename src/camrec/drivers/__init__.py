"""Camera drivers (vendor frontends). See `camrec.drivers.base` for the contract.

`get_driver(vendor, env)` picks the driver for a session:

- a fake rig (`CAMREC_FAKE_RIG`): the fake driver; with `CAMREC_FAKE_ROUTE=pylon` Basler cameras go through the
  real Basler driver over fakepylon instead (same fake devices, faults and control channel);
- otherwise Basler uses pypylon, FLIR uses the Spinnaker GenTL producer through Harvesters, and PiOpsin cameras
  are reached over the network.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from camrec import vendors
from camrec.drivers.base import CameraDriver

FAKE_ROUTE_VAR = "CAMREC_FAKE_ROUTE"


def get_driver(vendor: str, env: Mapping[str, str] | None = None, route: str | None = None) -> CameraDriver:
    env = os.environ if env is None else env
    route = route or vendors.default_route(vendor)
    if route is not None and route not in vendors.routes(vendor):
        raise ValueError(f"{vendor} camera route {route!r} is unavailable")
    if env.get("CAMREC_FAKE_RIG"):
        from camrec.drivers.fake import FakeDriver
        fake = FakeDriver(env=env)
        if vendor == "basler" and route == "pylon" and env.get(FAKE_ROUTE_VAR) == "pylon":
            from camrec.drivers.basler import BaslerDriver
            from camrec.testing import fakepylon
            return BaslerDriver(pylon=fakepylon.bound(fake.devices))
        return fake
    if vendor == "basler" and route == "pylon":
        from camrec.drivers.basler import BaslerDriver
        return BaslerDriver()
    if route == "piopsin":
        from camrec.drivers.piopsin import PiopsinDriver

        return PiopsinDriver(env=env)
    if route == "gentl":
        from camrec.drivers.genicam import GenTLDriver

        return GenTLDriver(env=env, vendor=vendor)
    raise NotImplementedError(f"no native camera driver is available for vendor {vendor!r}")
