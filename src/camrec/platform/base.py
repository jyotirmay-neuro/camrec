"""Honest platform service states and lifetime handles (plan §9)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ServiceStatus:
    state: str
    reason: str = ""

    def __post_init__(self) -> None:
        if self.state not in ("ok", "degraded", "unavailable"):
            raise ValueError(f"invalid service state {self.state!r}")
        if self.state != "ok" and not self.reason:
            raise ValueError("a degraded or unavailable service needs a reason")


OK = ServiceStatus("ok")


def degraded(reason: str) -> ServiceStatus:
    return ServiceStatus("degraded", reason)


def unavailable(reason: str) -> ServiceStatus:
    return ServiceStatus("unavailable", reason)


SERVICE_NAMES = ("keep_awake", "shutdown_hold", "priority", "child_lifetime", "pause_encoder", "lock_ram",
                 "available_ram", "preallocate", "durable_write", "filesystem_check", "os_drive_reserve",
                 "single_instance", "restart_pending", "power", "gpu_names", "usb_topology", "camera_access")
