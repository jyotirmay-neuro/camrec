"""Encode and join job records (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from camrec.core.pixels import spec as pixel_spec

# ---------------------------------------------------------------------------
# Chunk encoder / verifier
# ---------------------------------------------------------------------------

@dataclass
class ChunkJob:
    raw_path: Path
    staging_dir: Path
    final_dir: Path
    stem: str
    width: int
    height: int
    fps: float
    frame_count: int | None = None      # None: derive from RAW size (recovery)
    recovery: bool = False
    attempt: int = 1
    not_before: float = 0.0
    codec: str = "FFV1"                 # sessions without a codec field are v5.2 = FFV1
    preset: str = ""
    crf: float | None = None            # quality value of the encoder (CRF / CQ / QP)
    encoder: str = ""                   # ffmpeg encoder; "" = the codec's CPU encoder
    pixel_format: str = "Mono8"
    gpu_failures: int = 0
    pending_decision: Any = None        # camrec: parked until the mixed-encoder question is answered
    pending_reason: str = ""

    @property
    def frame_bytes(self) -> int:
        return pixel_spec(self.pixel_format).frame_bytes(self.width, self.height)


@dataclass
class JoinJob:
    """Join the verified chunks of one finished recording into one file."""
    root: Path
    not_before: float = 0.0
