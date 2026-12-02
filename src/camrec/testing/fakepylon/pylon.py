"""Fake `pypylon.pylon` module. See `camrec.testing.fakepylon` for how to install it.

The camera itself (nodes, frames, faults) lives in `camrec.testing.device` and is shared with the fake
driver. This module adds the pypylon surface, checked against pypylon 26.10 and Basler's camera emulator:
- a missing node returns a `PlaceholderParameter` (pypylon >= 26.6) unless `placeholder_nodes=False`;
  nodes expose IsReadable/IsWritable/IsValid (there is no IsAvailable method);
- a chunk that was not enabled is missing from the grab result (AttributeError);
- assigning a node directly (`cam.Width = 10`) still works but warns, as in pypylon >= 3.0;
- `cam.fake.gate` holds frames back so a test can deliver an exact number of them.
"""

from __future__ import annotations

import warnings
from typing import Any

import numpy as np

from camrec.testing.device import (
    CHUNK_NODES,
    AccessException,
    FakeDevice,
    Gate,
    GenericException,
    InvalidArgumentException,
    LogicalErrorException,
    Parameter,
    PlaceholderParameter,
    RuntimeException,
    TimeoutException,
    make_frame,
)
from camrec.testing.specs import FakeCameraSpec, FaultPlan

__all__ = ["CHUNK_NODES", "AccessException", "Gate", "GenericException", "InvalidArgumentException",
           "LogicalErrorException", "Parameter", "PlaceholderParameter", "RuntimeException", "TimeoutException",
           "make_frame", "FakeCamera", "GrabResult", "InstantCamera", "TlFactory", "DeviceInfo",
           "ConfigurationEventHandler", "configure", "fake_camera", "grab_result"]

__version__ = "26.8.0+camrec.fake"

GrabStrategy_OneByOne = 0
GrabStrategy_LatestImageOnly = 1
GrabStrategy_LatestImages = 2
GrabStrategy_UpcomingImage = 3
TimeoutHandling_Return = 0
TimeoutHandling_ThrowException = 1
RegistrationMode_Append = 0
RegistrationMode_ReplaceAll = 1
Cleanup_None = 0
Cleanup_Delete = 1


class ConfigurationEventHandler:
    def OnCameraDeviceRemoved(self, camera):  # noqa: N802 - pylon naming
        pass


class _ChunkValue:
    def __init__(self, value):
        self.Value = value

    def GetValue(self):  # noqa: N802
        return self.Value


class GrabResult:
    def __init__(self, array: np.ndarray, *, block_id: int, frame_id: int, timestamp: int, offset_x: int,
                 offset_y: int, chunks: dict[str, Any]):
        self._array = array
        self.BlockID = block_id
        self.ID = block_id
        self.ImageNumber = frame_id + 1
        self.TimeStamp = timestamp
        self.Width = array.shape[1]
        self.Height = array.shape[0]
        self.OffsetX = offset_x
        self.OffsetY = offset_y
        self.ErrorCode = 0
        self.ErrorDescription = ""
        self._chunks = chunks
        self._released = False

    def __getattr__(self, name):
        if name.startswith("Chunk"):
            chunks = self.__dict__.get("_chunks", {})
            if name in chunks:
                return _ChunkValue(chunks[name])
            raise AttributeError(f"no attribute '{name}' in GrabResult")
        raise AttributeError(name)

    def IsValid(self):  # noqa: N802
        return not self._released

    def GrabSucceeded(self):  # noqa: N802
        return True

    def HasCRC(self):  # noqa: N802
        return "ChunkPayloadCRC16" in self._chunks

    def CheckCRC(self):  # noqa: N802
        return True

    def GetArrayZeroCopy(self):  # noqa: N802
        arr = self._array.view()
        arr.flags.writeable = False

        class _Ctx:
            def __enter__(self_inner):
                return arr

            def __exit__(self_inner, *exc):
                return False
        return _Ctx()

    @property
    def Array(self):  # noqa: N802
        return self._array.copy()

    def GetArray(self):  # noqa: N802
        return self._array.copy()

    def Release(self):  # noqa: N802
        self._released = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.Release()
        return False


def grab_result(device: FakeDevice, timeout_ms: int) -> GrabResult:
    """The next frame of any fake device (fakepylon's own, or one shared with the fake driver)."""
    raw = device.next_raw(timeout_ms)
    return GrabResult(raw.array, block_id=raw.block_id, frame_id=raw.frame_id, timestamp=raw.timestamp,
                      offset_x=raw.offset_x, offset_y=raw.offset_y, chunks=raw.chunks)


class FakeCamera(FakeDevice):
    """The shared fake device plus the pylon-shaped grab call."""

    def next_result(self, timeout_ms: int) -> GrabResult:
        return grab_result(self, timeout_ms)

    def remove(self):
        self.disconnect(None)


# ---------------------------------------------------------------------------- registry and factory

_REGISTRY: dict[str, FakeCamera] = {}
_PLACEHOLDERS = True


def configure(cameras: list[FakeCameraSpec], faults: dict[str, FaultPlan], placeholder_nodes: bool = True,
              clock: str = "virtual") -> None:
    global _PLACEHOLDERS
    _REGISTRY.clear()
    _PLACEHOLDERS = placeholder_nodes
    for spec in cameras:
        _REGISTRY[spec.serial] = FakeCamera(spec, faults.get(spec.serial) or FaultPlan(), clock)


def fake_camera(serial: str) -> FakeCamera:
    return _REGISTRY[serial]


class DeviceInfo:
    def __init__(self, cam: FakeCamera):
        self._cam = cam

    def GetSerialNumber(self):  # noqa: N802
        return self._cam.spec.serial

    def GetModelName(self):  # noqa: N802
        return self._cam.spec.model

    def GetVendorName(self):  # noqa: N802
        return "Basler"

    def GetDeviceClass(self):  # noqa: N802
        return "BaslerGigE" if self._cam.spec.interface == "gige" else "BaslerUsb"

    def GetFriendlyName(self):  # noqa: N802
        return f"{self._cam.spec.model} ({self._cam.spec.serial})"

    def GetUserDefinedName(self):  # noqa: N802
        return ""


class TlFactory:
    _instance = None

    @classmethod
    def GetInstance(cls):  # noqa: N802
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def EnumerateDevices(self):  # noqa: N802
        return [DeviceInfo(c) for c in _REGISTRY.values() if c.spec.vendor == "basler" and c.present()]

    def CreateDevice(self, info: DeviceInfo):  # noqa: N802
        return info._cam


class _StreamGrabberNodeMap:
    def __init__(self, cam: FakeCamera):
        self._cam = cam

    def GetNode(self, name):  # noqa: N802
        if name not in self._cam.stats:
            raise LogicalErrorException(f"Node {name} not in stream grabber node map")
        return Parameter(name, getter=lambda: self._cam.stats[name], writable=False)


class InstantCamera:
    def __init__(self, device: FakeCamera | None = None):
        object.__setattr__(self, "fake", device)
        object.__setattr__(self, "_open", False)
        object.__setattr__(self, "_grabbing", False)
        object.__setattr__(self, "MaxNumBuffer", Parameter("MaxNumBuffer", 10, minimum=1, maximum=4096))
        if device is not None:
            device.owner = self

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        dev = object.__getattribute__(self, "fake")
        if dev is not None and name in dev.nodes:
            return dev.nodes[name]
        if _PLACEHOLDERS:
            return PlaceholderParameter(name)
        raise AttributeError(f"The camera has no node {name}")

    def __setattr__(self, name, value):
        dev = object.__getattribute__(self, "fake")
        if dev is not None and name in dev.nodes:
            warnings.warn(f"Setting a feature value by direct assignment is deprecated. Use <nodemap>.{name}.Value",
                          DeprecationWarning, stacklevel=2)
            dev.nodes[name].Value = value
            return
        object.__setattr__(self, name, value)

    def Attach(self, device):  # noqa: N802
        object.__setattr__(self, "fake", device)
        device.owner = self

    def RegisterConfiguration(self, handler, mode, cleanup):  # noqa: N802
        if mode == RegistrationMode_ReplaceAll:
            self.fake.handlers.clear()
        if handler is not None:
            self.fake.handlers.append(handler)

    def Open(self):  # noqa: N802
        if self.fake.removed:
            if not self.fake.present():
                raise RuntimeException("The device has been removed from the PC")
            self.fake.reconnect()
        object.__setattr__(self, "_open", True)

    def IsOpen(self):  # noqa: N802
        return self._open

    def Close(self):  # noqa: N802
        self.StopGrabbing()
        object.__setattr__(self, "_open", False)

    def DestroyDevice(self):  # noqa: N802
        object.__setattr__(self, "_open", False)

    def IsCameraDeviceRemoved(self):  # noqa: N802
        return self.fake.removed

    def StartGrabbing(self, strategy=GrabStrategy_OneByOne, *args):  # noqa: N802
        if not self._open:
            raise LogicalErrorException("Camera is not open")
        object.__setattr__(self, "_grabbing", True)

    def StopGrabbing(self):  # noqa: N802
        object.__setattr__(self, "_grabbing", False)

    def IsGrabbing(self):  # noqa: N802
        return self._grabbing

    def RetrieveResult(self, timeout_ms, handling=TimeoutHandling_ThrowException):  # noqa: N802
        if not self._grabbing:
            raise RuntimeException("The grab is not running")
        try:
            return grab_result(self.fake, int(timeout_ms))
        except TimeoutException:
            if handling == TimeoutHandling_Return:
                return None
            raise

    def GetStreamGrabberNodeMap(self):  # noqa: N802
        return _StreamGrabberNodeMap(self.fake)

    def GetDeviceInfo(self):  # noqa: N802
        return DeviceInfo(self.fake)
