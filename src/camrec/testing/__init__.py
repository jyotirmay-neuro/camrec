"""Hardware-free test support: fake camera rig, fake driver, simulated sync device, v5.4 characterisation.

Shipped with the package so `camrec self-check` and the acceptance suites can run without hardware.
"""

from camrec.testing import fake_gpu, legacy
from camrec.testing.rig import ControlChannel, FakeRig
from camrec.testing.specs import FakeCameraSpec, FaultPlan, RigSpec
from camrec.testing.sync_sim import SimulatedSyncDevice

__all__ = ["ControlChannel", "FakeCameraSpec", "FakeRig", "FaultPlan", "RigSpec", "SimulatedSyncDevice",
           "fake_gpu", "legacy"]
