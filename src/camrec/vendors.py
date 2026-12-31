"""The camera makers camrec records from: names for people, and the driver routes each one has."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Vendor:
    label: str                      # shown to the user
    routes: tuple[str, ...]         # the first one is the default
    connect_hint: str = "Connect the camera to a USB 3 port and close the maker's viewer program."


VENDORS = {
    "basler": Vendor("Basler", ("pylon", "gentl")),
    "flir": Vendor("Teledyne FLIR", ("gentl",)),
    "piopsin": Vendor("PiOpsin", ("piopsin",),
                      "Switch the camera on, connect it to this computer's network, and wait until its light is steady."),
}
NATIVE_VENDORS = tuple(VENDORS)


def label(vendor: str) -> str:
    known = VENDORS.get(vendor)
    return known.label if known else vendor.title()


def routes(vendor: str) -> tuple[str, ...]:
    known = VENDORS.get(vendor)
    return known.routes if known else ()


def default_route(vendor: str) -> str | None:
    return next(iter(routes(vendor)), None)


def connect_hint(vendor: str) -> str:
    known = VENDORS.get(vendor)
    return known.connect_hint if known else VENDORS["basler"].connect_hint
