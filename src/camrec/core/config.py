"""Recorder constants and codec tables (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

APP_NAME = "Basler IR Recorder v5.4"

CAMERA_MODEL = "a2A2048-114umBAS"
SENSOR_WIDTH, SENSOR_HEIGHT = 2064, 1552

DEFAULT_FPS = 30.0
DEFAULT_EXPOSURE_US = 10000.0
DEFAULT_GAIN_DB = 0.0
DEFAULT_MAX_DURATION = "05:00:00"
DEFAULT_CHUNK_MINUTES = 5.0
MIN_CHUNK_MINUTES = 5.0
MAX_CHUNK_MINUTES = 60.0

# Resolution is reduced INSIDE the camera (FPGA binning), never on the PC.
# This camera accepts 1, 2 or 4 (3 is silently turned into 2).
BINNING_CHOICES = (1, 2, 4)
DEFAULT_BINNING = 2
DEFAULT_BINNING_MODE = "Average"     # same brightness as 1x1, less noise
RES_LABELS = {1: "Full  2064 x 1552", 2: "Half  1032 x 776  (2x2)", 4: "Quarter  516 x 388  (4x4)"}

# Live view only (recorded data is never changed). Fixed factors, never
# adapted per frame, so the picture changes only when the scene does.
VIEW_CHOICES = {"Real values (x1)": 1, "Brighter x2": 2, "Brighter x4": 4,
                "Brighter x8": 8, "Brighter x16": 16}

# Acquisition / RAM buffering.
PYLON_BUFFER_BYTES = 256 * 1024 * 1024         # pylon driver buffers, sized by frame
PYLON_BUFFER_MIN, PYLON_BUFFER_MAX = 50, 600
CAMERA_COUNTER_POLL_S = 2.0
RETRIEVE_TIMEOUT_MS = 1000
NO_FRAME_STALL_S = 3.0
RECONNECT_INTERVAL_S = 2.0
POOL_AUTO_MAX_BYTES = 1024 * 1024 * 1024       # auto RAM pool: <= 1 GiB ...
POOL_AUTO_FREE_RAM_FRACTION = 0.25             # ... and <= 25 % of free RAM
POOL_MIN_FRAMES = 32
RAM_HEADROOM_BYTES = 512 * 1024 * 1024

# Disk.
FSYNC_INTERVAL_S = 5.0                         # max data at risk on power cut
CSV_FLUSH_INTERVAL_S = 0.0                     # metadata row hits the OS with its frame
DISK_CHECK_INTERVAL_S = 5.0
DISK_RESERVE_BYTES = 2 * 1024 ** 3
OS_DRIVE_RESERVE_BYTES = 15 * 1024 ** 3
WRITER_GIVE_UP_AFTER_STOP_S = 60.0
HDD_RATE_WARN_BPS = 60e6

# Encoder.
ENCODER_SUSPEND_POOL_FRACTION = 0.20
ENCODER_RESUME_POOL_FRACTION = 0.05
ENCODE_MAX_ATTEMPTS = 2
ENCODE_RETRY_DELAY_S = 10.0

# GUI.
STATUS_UPDATE_MS = 250
DISPLAY_UPDATE_MS = 50
DISPLAY_UPDATE_MS_RECORDING = 100
LOG_WIDGET_MAX_LINES = 2000

# Video codecs.
#   H265 (default) / H264: visually lossless. Every frame is kept, in order,
#       frame-accurate; the encoder stores differences between neighbouring
#       frames, so a static arena costs almost nothing. NOT bit-exact: sensor
#       noise is smoothed. Every frame is still decoded again and compared
#       with the RAW (PSNR, bias) before the RAW is deleted.
#   FFV1: bit-exact lossless, every frame an MD5 match. Stays huge because
#       sensor noise cannot be compressed (8 h at Half ~ 80-350 GB).
# Chunks are always MKV; when a recording is complete and every chunk is
# verified, the chunks are joined (stream copy, no re-encode) into one file.
DEFAULT_CODEC = "H265"
H265_CRF = 20                    # retune with --bench on real footage
H264_CRF = 20
GOP_FRAMES = 60                  # keyframe every 2 s at 30 fps: fast, exact seeking
LOSSY_PRESETS = ("medium", "fast", "faster", "veryfast")   # smallest/slowest first
DEFAULT_PRESET = "faster"        # until CHECK this PC has measured this PC
PRESET_SPEED_MARGIN = 1.5        # encode + check must run >= 1.5x the camera fps
MIN_FRAME_PSNR_DB = 30.0         # vs the noisy RAW; noise removal alone gives ~36-42 dB
MAX_MEAN_BIAS = 1.0              # grey levels; catches a range / format mistake
CODECS = {
    "H265": {"name": "H.265", "label": "H.265 - visually lossless, small (default)",
             "lossless": False, "crf": H265_CRF, "lib": "libx265",
             "est_ratio": 0.006, "joined_ext": ".mp4"},
    "H264": {"name": "H.264", "label": "H.264 - visually lossless, most compatible",
             "lossless": False, "crf": H264_CRF, "lib": "libx264",
             "est_ratio": 0.010, "joined_ext": ".mp4"},
    "FFV1": {"name": "FFV1", "label": "FFV1 - bit-exact lossless, very large",
             "lossless": True, "crf": None, "lib": "ffv1",
             "est_ratio": 0.6, "joined_ext": ".mkv"},
}
CODEC_BY_LABEL = {v["label"]: k for k, v in CODECS.items()}

# GPU (hardware) encoders: the graphics chip encodes, the CPU stays free for
# the camera and the disk. A GPU encoder is used ONLY after a test encode on
# this PC, in this program run, decoded back to the right pixels (same check
# as every real chunk). Each has a full-featured and a "safe" variant (no
# B-frames / AQ) for older GPUs. Quality values below give about the same
# file size as x265 CRF 20 (measured on noisy synthetic frames).
GPU_ENCODERS = {
    "H265": (("NVIDIA", "hevc_nvenc"), ("Intel", "hevc_qsv"), ("AMD", "hevc_amf"),
             ("VAAPI", "hevc_vaapi"), ("VideoToolbox", "hevc_videotoolbox")),
    "H264": (("NVIDIA", "h264_nvenc"), ("Intel", "h264_qsv"), ("AMD", "h264_amf"),
             ("VAAPI", "h264_vaapi"), ("VideoToolbox", "h264_videotoolbox")),
}
GPU_QUALITY = {"hevc_nvenc": 28, "h264_nvenc": 28, "hevc_qsv": 24, "h264_qsv": 24,
               "hevc_amf": 22, "h264_amf": 22, "hevc_vaapi": 22, "h264_vaapi": 22,
               "hevc_videotoolbox": 65, "h264_videotoolbox": 65}
GPU_VARIANTS = ("hq", "safe")
GPU_PROBE_TIMEOUT_S = 60
MIXED_ASK_TIMEOUT_S = 180        # GPU failed while recording: unanswered -> CPU (protects the disk)
ENCODER_CHOICES = {
    "auto": "Auto - GPU if the CPU is too slow",
    "cpu": "CPU only",
    "gpu": "GPU (graphics chip) if it works",
}
ENCODER_CHOICE_BY_LABEL = {v: k for k, v in ENCODER_CHOICES.items()}
DEFAULT_ENCODER_CHOICE = "auto"


# The fake rig's pretend GPU encoder (camrec.testing.fake_gpu): libx264 underneath, GPU code paths on top.
FAKE_GPU_ENCODER = "fakegpu"


def is_gpu_encoder(enc: str | None) -> bool:
    return bool(enc) and (enc == FAKE_GPU_ENCODER or enc.split("_")[-1] in
                          ("nvenc", "qsv", "amf", "vaapi", "videotoolbox"))
VIDEO_CONTAINER = "mkv"
JOIN_MARK = "join"               # session.json flag: only v5.3+ sessions are ever joined
STAGING_DIRNAME = "raw_staging"
DECODED_MD5_SUFFIX = "_decoded_md5.txt"   # per chunk: MD5 of every decoded video frame
MIXED_WARNING_FILE = "MIXED-ENCODERS - READ ME.txt"
REAL_TIMESTAMPS_FILE = "REAL FRAME TIMES - READ ME.txt"
ACTIVE_MARKER = ".recording_active"

CSV_HEADER = [
    "chunk_frame_index", "received_index", "block_id", "frame_id",
    "camera_timestamp_ticks", "camera_timestamp_s",
    "frame_time_ns", "frame_time_utc",
    "system_time_ns", "system_time_utc", "host_latency_us", "monotonic_ns",
    "exposure_us", "gain_db", "crc_ok",
    "width", "height", "offset_x", "offset_y", "pixel_format",
    "segment", "raw_byte_offset", "md5",
    # camrec additions (plan §6.5): appended so the v5.4 columns keep their positions
    "illum_state", "pulse_index", "line_status",
]
