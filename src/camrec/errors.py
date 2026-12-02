"""Exceptions raised by the Controller API (docs/testing/ACCEPTANCE_CONTRACT.md §3)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


class CamrecError(Exception):
    """Base class for every error camrec raises on purpose."""


class VendorMismatch(CamrecError):
    """A camera of another vendor was added to a session (one vendor per session)."""


class SubjectRequired(CamrecError):
    """A camera was added or started without a subject ID."""


class CameraInUse(CamrecError):
    """The camera is already open in another camrec instance (or another recording of this one)."""


class ExcludedCamera(CamrecError):
    """The camera type is permanently excluded (line-scan, BCON/MIPI/GMSL, Camera Link, 3D/ToF)."""


class AmbiguousMatch(CamrecError):
    """Several camera model descriptors match a camera equally well (an exact tie is never a silent pick)."""


class ProfileError(CamrecError):
    """A profile or configuration value is invalid; the message names the offending key."""


class DurationTooLong(ProfileError):
    """A fixed recording duration above 24:00:00 was requested (a ProfileError: the message names the key)."""


class RefusedByPreflight(CamrecError):
    """A pre-flight check made loss certain, so the recording did not start."""

    def __init__(self, message: str, verdicts: Sequence[Any] = ()):
        super().__init__(message)
        self.verdicts = list(verdicts)
