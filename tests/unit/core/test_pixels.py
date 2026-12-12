"""PFNC byte layouts and canonical RAW format limits."""

import numpy as np
import pytest

from camrec.core.pixels import pack, spec, unpack
from camrec.core.verify import frame_quality


@pytest.mark.parametrize("fmt,expected", [
    ("Mono12p", bytes.fromhex("23 c1 ab")),
    ("Mono12Packed", bytes.fromhex("12 c3 ab")),
])
def test_mono12_packing_has_known_distinct_byte_layouts(fmt, expected):
    values = np.array([[0x123, 0xABC]], dtype=np.uint16)
    assert pack(values, fmt) == expected
    assert np.array_equal(unpack(expected, fmt, 2, 1), values)


def test_mono10p_round_trip_and_row_boundary():
    values = np.array([[0, 0x3ff, 0x155, 0x2aa]], dtype=np.uint16)
    assert np.array_equal(unpack(pack(values, "Mono10p"), "Mono10p", 4, 1), values)
    with pytest.raises(ValueError, match="row width"):
        pack(values[:, :3], "Mono10p")


@pytest.mark.parametrize("fmt,bits,channels,pix_fmt", [
    ("Mono8", 8, 1, "gray"), ("Mono10", 10, 1, "gray10le"),
    ("Mono12", 12, 1, "gray12le"), ("Mono16", 16, 1, "gray16le"),
    ("BayerRG8", 8, 1, "gray"), ("RGB8", 8, 3, "rgb24"),
])
def test_storage_layout_and_psnr_peak(fmt, bits, channels, pix_fmt):
    info = spec(fmt)
    assert info.significant_bits == bits
    assert info.channels == channels
    assert info.ffmpeg_pix_fmt == pix_fmt
    assert info.psnr_peak == (1 << bits) - 1
    assert info.frame_bytes(4, 3) == 12 * channels * (2 if bits > 8 else 1)


def test_payload_length_and_range_are_rejected():
    with pytest.raises(ValueError, match="payload length"):
        unpack(b"\0" * 4, "Mono12p", 4, 1)
    with pytest.raises(ValueError, match="0..4095"):
        pack(np.array([[4096, 0]], dtype=np.uint16), "Mono12p")


@pytest.mark.parametrize("fmt", ["Mono10", "Mono12", "Mono16"])
def test_quality_bias_is_measured_in_source_lsb(fmt):
    raw = np.array([10, 20, 30, 40], dtype=np.uint16)
    decoded = raw + 1
    psnr, bias, max_error = frame_quality(memoryview(decoded), memoryview(raw), pixel_format=fmt)
    assert bias == 1 and max_error == 1
    assert psnr == pytest.approx(20 * np.log10(spec(fmt).psnr_peak))
