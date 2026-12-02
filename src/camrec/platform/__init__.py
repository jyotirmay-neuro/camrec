"""Platform services (Windows, Linux, macOS). Honest per-service status arrives in Phase 1 Task 14;
until then `camrec.platform.compat` holds v5.4's Windows helpers unchanged.

`acquire_instance_lock(path)` (contract §9) is available now: the recording lock and the camera "in use" lock
need it from Task 6 on.
"""

from camrec.platform.locks import Lock, acquire_instance_lock, is_locked

__all__ = ["Lock", "acquire_instance_lock", "is_locked"]
