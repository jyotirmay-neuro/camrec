"""Hardware-free test support: fake camera rig, simulated sync device, v5.4 characterisation.

Shipped with the package so `camrec self-check` and the acceptance suites can run without hardware.
`fakepylon` and the v5.4 runner (`camrec.testing.legacy.run_v54`) are Phase 1 Task 2; the fake rig and
fake driver arrive in Task 3.
"""

from camrec.testing import legacy
from camrec.testing.specs import FakeCameraSpec, FaultPlan, RigSpec

__all__ = ["FakeCameraSpec", "FaultPlan", "RigSpec", "legacy"]
