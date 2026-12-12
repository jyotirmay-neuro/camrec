"""Pixel-format layout at the camera boundary and in the RAW/FFmpeg pipeline.

Packed PFNC payloads are expanded to little-endian uint16 before acquisition
MD5, pool storage or encoding. The original PFNC name remains in metadata.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class PixelSpec:
    name: str
    significant_bits: int
    dtype: np.dtype
    channels: int
    ffmpeg_pix_fmt: str
    cfa_pattern: str | None = None
    packed: bool = False

    @property
    def bytes_per_pixel(self) -> int:
        return self.dtype.itemsize * self.channels

    @property
    def psnr_peak(self) -> int:
        return (1 << self.significant_bits) - 1

    def shape(self, width: int, height: int) -> tuple[int, ...]:
        return (height, width, self.channels) if self.channels > 1 else (height, width)

    def frame_bytes(self, width: int, height: int) -> int:
        return width * height * self.bytes_per_pixel


_U8 = np.dtype("u1")
_U16 = np.dtype("<u2")
FORMATS = {
    "Mono8": PixelSpec("Mono8", 8, _U8, 1, "gray"),
    "Mono10": PixelSpec("Mono10", 10, _U16, 1, "gray10le"),
    "Mono12": PixelSpec("Mono12", 12, _U16, 1, "gray12le"),
    "Mono16": PixelSpec("Mono16", 16, _U16, 1, "gray16le"),
    "Mono10p": PixelSpec("Mono10p", 10, _U16, 1, "gray10le", packed=True),
    "Mono12p": PixelSpec("Mono12p", 12, _U16, 1, "gray12le", packed=True),
    "Mono12Packed": PixelSpec("Mono12Packed", 12, _U16, 1, "gray12le", packed=True),
    "RGB8": PixelSpec("RGB8", 8, _U8, 3, "rgb24"),
    "BGR8": PixelSpec("BGR8", 8, _U8, 3, "bgr24"),
    **{f"Bayer{pattern}8": PixelSpec(f"Bayer{pattern}8", 8, _U8, 1, "gray", pattern)
       for pattern in ("RG", "GR", "GB", "BG")},
}


def spec(format_name: str) -> PixelSpec:
    try:
        return FORMATS[format_name]
    except KeyError:
        raise ValueError(f"unsupported PFNC pixel format {format_name!r}") from None


def _values(array: np.ndarray, format_name: str) -> np.ndarray:
    info = spec(format_name)
    values = np.asarray(array)
    if values.ndim != 2 or info.channels != 1:
        raise ValueError(f"{format_name} packing requires a two-dimensional monochrome frame")
    if not np.issubdtype(values.dtype, np.integer) or np.any(values < 0) or np.any(values > info.psnr_peak):
        raise ValueError(f"{format_name} pixels must be integers in 0..{info.psnr_peak}")
    return values.astype(_U16, copy=False)


def pack(array: np.ndarray, format_name: str) -> bytes:
    """Pack a 2D test image in a camera's PFNC byte order.

    Mono12p is PFNC lsb-first continuous packing. Mono12Packed is the
    older GigE Vision paired-pixel layout; their bytes must never be confused.
    """
    values = _values(array, format_name)
    if format_name not in ("Mono12p", "Mono12Packed", "Mono10p"):
        return values.astype(spec(format_name).dtype, copy=False).tobytes()
    width = values.shape[1]
    group = 4 if format_name == "Mono10p" else 2
    if width % group:
        raise ValueError(f"{format_name} requires row width divisible by {group}")
    if format_name == "Mono10p":
        p = values.reshape(-1, 4).astype(np.uint64)
        word = p[:, 0] | (p[:, 1] << 10) | (p[:, 2] << 20) | (p[:, 3] << 30)
        return np.column_stack([(word >> shift).astype(np.uint8) for shift in (0, 8, 16, 24, 32)]).tobytes()
    p = values.reshape(-1, 2)
    first, second = p[:, 0], p[:, 1]
    out = np.empty((len(p), 3), dtype=np.uint8)
    if format_name == "Mono12p":
        out[:, 0] = first & 0xff
        out[:, 1] = (first >> 8) | ((second & 0xf) << 4)
    else:
        out[:, 0] = first >> 4
        out[:, 1] = (first & 0xf) | ((second & 0xf) << 4)
    out[:, 2] = second >> 4
    return out.tobytes()


def unpack(data: bytes | np.ndarray, format_name: str, width: int, height: int) -> np.ndarray:
    """Expand a packed camera payload to the canonical little-endian RAW shape."""
    info = spec(format_name)
    raw = memoryview(data).cast("B")
    if not info.packed:
        if len(raw) != info.frame_bytes(width, height):
            raise ValueError(f"{format_name} payload length is {len(raw)}, expected {info.frame_bytes(width, height)}")
        return np.frombuffer(raw, dtype=info.dtype).reshape(info.shape(width, height))
    group = 4 if format_name == "Mono10p" else 2
    if width % group:
        raise ValueError(f"{format_name} requires row width divisible by {group}")
    expected = width * height * info.significant_bits // 8
    if len(raw) != expected:
        raise ValueError(f"{format_name} payload length is {len(raw)}, expected {expected}")
    if format_name == "Mono10p":
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 5).astype(np.uint64)
        word = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16) | (b[:, 3] << 24) | (b[:, 4] << 32)
        out = np.column_stack([((word >> shift) & 0x3ff).astype(_U16) for shift in (0, 10, 20, 30)])
    else:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.uint16)
        if format_name == "Mono12p":
            first = b[:, 0] | ((b[:, 1] & 0xf) << 8)
        else:
            first = (b[:, 0] << 4) | (b[:, 1] & 0xf)
        second = (b[:, 2] << 4) | (b[:, 1] >> 4)
        out = np.column_stack((first, second))
    return out.reshape(height, width)
