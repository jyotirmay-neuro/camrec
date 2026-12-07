"""SyncLink v1 ASCII framing (plan §6.4). The CRC is CRC-8/SMBUS of the payload before ` *`."""

from __future__ import annotations

import re
from dataclasses import dataclass


class FramingError(ValueError):
    """A malformed, truncated, or corrupt SyncLink line."""


@dataclass(frozen=True)
class Message:
    seq: int
    kind: str
    fields: tuple[str, ...]


def crc8(data: bytes) -> int:
    """CRC-8/SMBUS: poly 0x07, init 0x00, refin/refout false, xorout 0x00."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ (0x07 if crc & 0x80 else 0)) & 0xFF
    return crc


def encode(seq: int, kind: str, *fields: object) -> bytes:
    if not 0 <= seq < 2**32:
        raise FramingError("sequence is outside uint32")
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", kind):
        raise FramingError("invalid SyncLink message type")
    parts = (str(seq), kind, *(str(f) for f in fields))
    if any(not p or any(ch.isspace() or ch == "*" for ch in p) for p in parts):
        raise FramingError("fields must be nonempty ASCII tokens")
    try:
        body = " ".join(parts).encode("ascii")
    except UnicodeEncodeError as exc:
        raise FramingError("SyncLink is ASCII only") from exc
    return body + f" *{crc8(body):02X}\n".encode("ascii")


def parse(line: bytes) -> Message:
    if len(line) > 512 or not line.endswith(b"\n") or line.count(b"*") != 1:
        raise FramingError("invalid SyncLink line length or ending")
    try:
        body, hex_crc = line[:-1].split(b" *", 1)
        if len(hex_crc) != 2 or not re.fullmatch(rb"[0-9A-Fa-f]{2}", hex_crc):
            raise ValueError("invalid CRC field")
        if crc8(body) != int(hex_crc, 16):
            raise ValueError("CRC mismatch")
        fields = body.decode("ascii").split(" ")
        if len(fields) < 2 or any(not part for part in fields):
            raise ValueError("invalid payload")
        seq = int(fields[0])
        if not 0 <= seq < 2**32 or not re.fullmatch(r"[A-Z][A-Z0-9_]*", fields[1]):
            raise ValueError("invalid sequence or message type")
        if fields[1] in {"P", "F", "E", "B"} and fields[-1].isdigit() and int(fields[-1]) >= 2**64:
            raise ValueError("device time exceeds uint64")
    except (UnicodeError, ValueError) as exc:
        raise FramingError(str(exc)) from exc
    return Message(seq, fields[1], tuple(fields[2:]))
