"""Platform services and recording lifetime helpers."""

import sys

from camrec.platform.base import SERVICE_NAMES, ServiceStatus
from camrec.platform.locks import Lock, acquire_instance_lock, is_locked


def _module():
    if sys.platform == "win32":
        from camrec.platform import windows
        return windows
    if sys.platform.startswith("linux"):
        from camrec.platform import linux
        return linux
    from camrec.platform import macos
    return macos


def services() -> dict[str, ServiceStatus]:
    result = _module().statuses()
    if set(result) != set(SERVICE_NAMES):
        raise RuntimeError("platform service report is incomplete")
    return result


def hold_keep_awake():
    if services()["keep_awake"].state != "ok":
        return None
    module = _module()
    if sys.platform == "win32":
        return module.WindowsKeepAwake()
    if sys.platform.startswith("linux"):
        return module.LogindInhibitor()
    return module.Caffeinate()


__all__ = ["Lock", "ServiceStatus", "acquire_instance_lock", "hold_keep_awake", "is_locked", "services"]
