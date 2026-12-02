"""Camera drivers (vendor frontends). See `camrec.drivers.base` for the contract.

`get_driver(vendor, env)` picks the driver for a session: the fake driver whenever a fake rig is configured
(`CAMREC_FAKE_RIG`), otherwise the vendor's native driver (Basler in Task 7, GenTL/FLIR in Phase 2).
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from camrec.drivers.base import CameraDriver


def get_driver(vendor: str, env: Mapping[str, str] | None = None) -> CameraDriver:
    env = os.environ if env is None else env
    if env.get("CAMREC_FAKE_RIG"):
        from camrec.drivers.fake import FakeDriver
        return FakeDriver(env=env)
    raise NotImplementedError(f"no native driver for vendor {vendor!r} yet (Basler arrives in Phase 1 Task 7)")
