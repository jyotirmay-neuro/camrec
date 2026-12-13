"""Common digital-edge result for DAQ file readers."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class DigitalSignal:
    sample_rate_hz: float
    events: dict[str, list[tuple[float, int]]] = field(default_factory=dict)

    @property
    def channels(self) -> tuple[str, ...]:
        return tuple(self.events)

    def edges(self, channel: str) -> list[tuple[float, int]]:
        if channel not in self.events:
            raise KeyError(f"digital channel {channel!r} is absent")
        return self.events[channel]
