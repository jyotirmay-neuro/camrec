"""Synced camera groups (one clock for several cameras: sync device or external pulses).

The group API (`Session.create_group`, `Group.start/wait_finished/compatibility`) is part of the Controller
contract; the clocking itself needs camera I/O (Task 12) and SyncLink (Task 13). Until then creating a group
says so instead of recording unsynced video that looks synced.
"""

from __future__ import annotations

from camrec.errors import CamrecError


class GroupsNotAvailable(CamrecError):
    """Synced groups need camera I/O and SyncLink (Phase 1 Tasks 12-13)."""


class Group:
    def __init__(self, *_args, **_kwargs):
        raise GroupsNotAvailable("synced groups arrive with camera I/O and SyncLink (Phase 1 Tasks 12-13)")
