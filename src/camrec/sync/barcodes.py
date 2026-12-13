"""Time-coded TTL words for matching clocks across independent recordings.

The waveform is defined here rather than imported from another project's
implementation. External hardware compatibility needs sample-file checks.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

_BITS = {"allen-openephys-v1": 32, "rsync": 32, "long-bar": 64}
_INTERVAL_S = 10.0
_START_WIDTH_S = 0.008
_ZERO_WIDTH_S = 0.002
_ONE_WIDTH_S = 0.004
_GAP_S = 0.002
_MAX_WORD_S = 0.7


@dataclass(frozen=True)
class Barcode:
    t_s: float
    value: int


class Encoder:
    def __init__(self, fmt: str, seed: int = 0, interval_s: float = _INTERVAL_S):
        if fmt not in _BITS:
            raise ValueError(f"unknown barcode format {fmt!r}")
        if interval_s <= _MAX_WORD_S:
            raise ValueError("barcode interval must exceed the maximum word duration")
        self.format = fmt
        self.seed = int(seed)
        self.interval_s = float(interval_s)

    def value_at(self, t_s: float) -> int:
        slot = round(t_s / self.interval_s)
        if slot < 0:
            raise ValueError("barcode time cannot be negative")
        data = f"{self.format}:{self.seed}:{slot}".encode("ascii")
        return int.from_bytes(hashlib.blake2s(data, digest_size=_BITS[self.format] // 8).digest(), "little")

    def edges(self, duration_s: float) -> list[tuple[float, int]]:
        if duration_s < 0:
            raise ValueError("duration cannot be negative")
        out: list[tuple[float, int]] = []
        for slot in range(int(duration_s // self.interval_s) + 1):
            start = slot * self.interval_s
            if start >= duration_s:
                break
            value = self.value_at(start)
            t = start
            out.extend(((t, 1), (t + _START_WIDTH_S, 0)))
            t += _START_WIDTH_S + _GAP_S
            for bit in range(_BITS[self.format]):
                width = _ONE_WIDTH_S if value & (1 << bit) else _ZERO_WIDTH_S
                out.extend(((t, 1), (t + width, 0)))
                t += width + _GAP_S
        return out


def encoder(fmt: str, seed: int = 0, interval_s: float = _INTERVAL_S) -> Encoder:
    return Encoder(fmt, seed, interval_s)


def decode(fmt: str, edges: list[tuple[float, int]]) -> list[Barcode]:
    if fmt not in _BITS:
        raise ValueError(f"unknown barcode format {fmt!r}")
    if not edges:
        return []
    transitions = sorted((float(t), int(level)) for t, level in edges)
    if any(t < 0 or level not in (0, 1) for t, level in transitions):
        raise ValueError("barcode edges need nonnegative times and binary levels")
    pulses: list[tuple[float, float]] = []
    rise = None
    for t, level in transitions:
        if level:
            if rise is not None:
                raise ValueError("barcode has two rising edges without a falling edge")
            rise = t
        else:
            if rise is None or t <= rise:
                raise ValueError("barcode has a falling edge without a prior rising edge")
            if t - rise > _MAX_WORD_S:
                raise ValueError("barcode bar exceeds the decoder window")
            pulses.append((rise, t - rise))
            rise = None
    if rise is not None:
        raise ValueError("barcode ends with an unmatched rising edge")
    words: list[list[tuple[float, float]]] = []
    for pulse in pulses:
        if not words or pulse[0] - words[-1][-1][0] > 0.25:
            words.append([])
        words[-1].append(pulse)
    found = []
    for word in words:
        if len(word) != _BITS[fmt] + 1:
            continue
        start = word[0][0]
        if word[-1][0] - start > _MAX_WORD_S:
            raise ValueError("barcode word exceeds the decoder window")
        if not 0.006 <= word[0][1] <= 0.010:
            continue
        bits = word[1:]
        if any(not 0.001 <= width <= 0.005 for _, width in bits):
            continue
        value = sum((width >= 0.003) << bit for bit, (_, width) in enumerate(bits))
        found.append(Barcode(start, value))
    return found
