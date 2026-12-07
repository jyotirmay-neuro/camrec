"""A pretend GPU encoder for hardware-free tests of the GPU paths (fallback, mixed encoders, session limits).

When the fake rig sets `fake_gpu`, the encoder registry (Phase 1 Task 4) offers an encoder named "fakegpu".
It encodes with libx264 underneath but reports itself as a GPU encoder, and the rig's `gpu_fail_on_chunk`
fault makes it fail on purpose.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class EncoderSpec:
    name: str
    ffmpeg_codec: str
    is_gpu: bool
    codec_family: str


ENCODER = EncoderSpec(name="fakegpu", ffmpeg_codec="libx264", is_gpu=True, codec_family="H264")


def enabled(env: Mapping[str, str] | None) -> bool:
    from camrec.testing.rig import FakeRig
    if not env:
        return False
    rig = FakeRig.from_env(env)
    return bool(rig and rig.fake_gpu)
