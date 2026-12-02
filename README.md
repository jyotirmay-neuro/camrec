# Basler IR Recorder v5.4

Behaviour-video recorder for the Basler ace 2 R Basic **a2A2048-114umBAS** (USB3).
It records Mono8 at 30 fps, keeps every frame, and checks every frame of every video before
deleting the temporary data. At the end, one recording = **one video file** + one per-frame CSV.
v4.0 is kept as `basler_ir_recorder_v4_0.py` / `README_v4_0.md`.

## Video formats (v5.3+)

| Video choice | What it is | 8 h at Half res | Check before the RAW is deleted |
|---|---|---|---|
| **H.265** (default) | visually lossless, every frame kept, frame-accurate | **~1-8 GB** synthetic test; depends on sensor noise, measure with `--bench` | exact frame count; RAW MD5 = MD5 taken at acquisition; every decoded frame vs its RAW: PSNR >= 30 dB, mean bias <= 1 grey level |
| H.264 | same idea, plays everywhere, faster to encode, ~1.5-2x bigger | ~3-20 GB | same |
| FFV1 | bit-exact lossless | 80-350 GB | decoded MD5 = acquisition MD5 for every frame |

Why not lossless and small: 8 h at Half resolution is 690 GB RAW. Sensor noise is random and
cannot be compressed, so even the best lossless codec (FFV1) leaves 12-50 % of that. H.265 gets
to a few GB by storing what changes between neighbouring frames (a static arena costs almost
nothing) and by smoothing the noise. It is **not bit-exact**: per-pixel values differ from the
RAW by about the noise level (PSNR ~38-42 dB against the noisy RAW). The picture, the animal,
its position and timing are kept. Choose FFV1 when the exact sensor values matter.

Settings (top of `basler_ir_recorder.py`): `H265_CRF` = 20 / `H264_CRF` = 20 (lower = closer to
the RAW and bigger), keyframe every `GOP_FRAMES` = 60 frames (2 s; exact seeking),
full-range 8-bit 4:2:0 (grey 0-255 is stored unchanged as luma 0-255). Tune the CRF once on
real footage:

    python basler_ir_recorder.py --bench <recording>\chunk_00000.mkv      (an FFV1 chunk)

It prints GB per 8 h, PSNR and speed for H.265 CRF 16-24 and H.264 CRF 18-22.

The encoder **preset** (speed vs size; quality is fixed by the CRF) is chosen per recording from
the speed `CHECK this PC.bat` measured on this PC: the slowest preset that still runs >= 1.5x
the camera's frame rate. It stays fixed for the whole recording so the chunks can be joined.

## GPU encoding (v5.3+)

The graphics chip can do the H.265 / H.264 encoding, so the CPU stays free for the camera and
the disk. Supported: NVIDIA (NVENC), Intel (Quick Sync), AMD (AMF); all are inside the bundled
ffmpeg.

**Availability check first.** At every start (in the background, ~3 s) and in `CHECK this PC`,
each GPU encoder does a real test encode, is decoded again, and every frame must pass the same
check as a real chunk (frame count, PSNR, bias). Only an encoder that passes is offered; the
window shows "GPU ready: ..." or "GPU: none works on this PC". A GPU that is listed by Windows but
does not work (old driver, no encoder unit, remote desktop ...) is simply not used.

**Encoder** choice in the window: *Auto* (default) uses the CPU when `CHECK this PC` measured it
fast enough (smallest files), otherwise the GPU if it passed the check, otherwise the CPU anyway
(the backlog guard applies). *CPU only* / *GPU*. The encoder is fixed for the whole recording.

Measured on the development laptop at Half resolution: GPU encoders 200-370 fps (5-10x the camera)
with almost no CPU, vs x265 21-65 fps. Quality settings (`GPU_QUALITY`) give about the size of
x265 CRF 20 on noisy frames: NVENC CQ 28, AMF QP 22, Quick Sync ICQ 24 (Quick Sync could not be
tested here; the availability check guards it). `--bench` includes every working GPU encoder.

## If the GPU fails during a recording (mixed recordings)

Frames are never at risk (they are saved as RAW first). The failing chunk is tried once more on
the GPU (driver resets are often brief). Then the program **asks**:

- *Use the CPU for the rest of this recording* - the result is still **one merged video for the
  whole duration**, named `<recording>_MIXED-ENCODERS.mp4`;
- *Try the GPU again*;
- *Keep the RAW and decide later* (no merge; finish later with "Finish unfinished videos...").

While a recording is running, no answer within 3 minutes (`MIXED_ASK_TIMEOUT_S`) means "use the
CPU": otherwise the RAW backlog could fill the disk, which is the only way frames could be lost.
Headless `--recover` asks in the terminal (`--mixed ask`, default), or `--mixed cpu` / `--mixed keep`;
without a terminal it keeps the RAW. Chunks made with different encoders are never merged unless
the switch was approved; the decision (who, when, why) is stored in `session.json`
(`encoder_fallback`).

How a mixed recording is merged and harmonised:

- stream copy, no re-encode: each part keeps its own codec headers in-band (MP4 tag `hev1` /
  `avc3`), so one file plays from start to end;
- frame times are put on the exact 1/fps grid (one frame = 1/30 s, no container rounding);
- proven by decoding the whole merged file: every decoded frame's MD5 must equal the frame
  verified in its chunk (checked with the software decoder; the Windows GPU decoder was tested
  to give identical frames);
- **tags**: `_MIXED-ENCODERS` in the file name, `MIXED-ENCODERS - READ ME.txt` with the frame
  ranges per encoder, MP4 title/comment naming the encoder of each frame range, the merged CSV
  columns `encoder` / `encoder_quality` / `decoded_md5` for every frame, `recording_summary.json`
  `joined.mixed_encoders` + `segments`, and a warning in the window and log.

**The camera cannot compress.** The ace 2 *Basic* has no on-camera compression (Basler's
"Compression Beyond" is an ace 2 *Pro* feature, and it only reduces USB bandwidth, not file
size). Everything the camera can do is already done in the camera: binning, ROI, timestamps,
frame IDs, CRC.

## Live view and ROI

- **POP OUT (big window)** above the picture opens the live view in its own window: resizable,
  maximisable, movable to a second screen, **F11 = full screen** (Esc leaves it). It has START /
  STOP RECORDING, a status line (state, recording time, lost frames, fps), the warning banner,
  view brightness and the ROI tools. Closing it (or "Back to main window") docks the picture
  again; open/closed and its position are remembered.
- The picture is scaled to fit **both ways**: a small or cropped frame is enlarged with crisp
  pixels, so it fills the window. Only the visible view is drawn (no extra CPU when popped out).
  The recording is never scaled.
- **DRAW ROI ON LIVE VIEW** works in either window: drag a rectangle. A 5x **magnifier** with
  crosshair follows the cursor for exact corners, and the size is shown live as `x y  W x H`. The
  selection is kept in **camera pixels**, so it stays correct when the window is resized and shows
  in both views; the **x / y / w / h** fields can be typed to fine-tune it, then **APPLY ROI**.
- Under the picture: cursor position in camera pixels and the **recorded value** of that pixel
  (`CLIPPED` at 255).

## Sleep, hibernation, shutdown

While recording or converting, the program:

- **blocks automatic sleep and hibernation** (idle timeout), also with the screen locked - Windows
  power request "Basler IR Recorder: recording / converting video" (`powercfg /requests`, admin);
- on **Modern Standby** PCs (where "screen off" means standby) also keeps the screen on while
  recording; locking it is fine;
- **holds a Windows shutdown / restart / log-off** while recording: Windows shows "Recording in
  progress - shutting down now stops the recording" and offers Cancel;
- writes `pc_sleep` / `pc_resume` into `events.csv` if the PC goes to sleep anyway;
- shows a red banner if the charger is unplugged during a recording.

What **no program can block**, so the program warns before START and in `CHECK this PC`:
closing a laptop lid set to *sleep* (set "When I close the lid: Do nothing" for recording laptops),
the power button, Start > Sleep, critical battery (plug in the charger), and a forced Windows
Update restart (pause updates before long sessions). If it happens anyway, the frames written so
far are safe (at most the last 5 s), and the next start finishes the videos.

## Slow recording PC: why frames are not lost

Encoding never touches the frames on their way to disk:

```
camera -> pylon buffers -> locked RAM buffer -> RAW written to disk immediately   (1-4 % CPU, high priority)
                                                 |
                       ffmpeg, below-normal priority, paused when the writer needs the disk
                       (separate process: it can be slow, it cannot drop or change a frame)
```

If the PC converts slower than the camera records, the finished RAW chunks wait on disk: the
**disk is the buffer**. The encoder catches up after the recording, then joins. Before START
the program computes that backlog from the measured speed: it warns how much extra disk space
it needs, and **refuses to start if the disk would fill** (that is the only way a slow encoder
could ever cost frames). Quality does not depend on PC speed: the CRF is fixed and every frame
is checked; a slower PC only gets a faster preset (bigger file).

## For the people recording

Two ways to put it on a PC, both offline and complete (Python, all libraries, ffmpeg):

- **`dist\BaslerRecorder_Setup.exe` - click to install.** Asks for the folder (default
  `C:\BaslerRecorder`), creates Desktop + Start-menu shortcuts and an uninstall entry in
  "Apps & features", then runs the PC check. No administrator rights. It is not code-signed:
  Windows SmartScreen may say "Windows protected your PC" -> *More info* -> *Run anyway*.
  **Upgrading:** running it again *uninstalls the version already on the PC first* (with this
  package's own uninstaller, not the old one) and only then installs the new version, so no file
  of an older version is left mixed in with the new one. It does this for the installation the
  registry knows about and for the chosen folder, when those differ. Kept across the upgrade,
  because they belong to the PC and not to the version: `app\recorder_settings.json` (measured
  encoder speed, chosen folder) and this PC's `logs`. Recordings are never touched, and nothing
  else that was put in the install folder is deleted. `install.ps1 -KeepOldFiles` installs over
  the top instead, if that is ever needed.
- **`dist\BaslerRecorder.zip` - portable.** Unzip anywhere on a local drive; nothing is installed.

The step-by-step guide is `HOW TO USE.txt`. In short:

1. Once per PC: install (or unzip), then run `CHECK this PC` (it also checks the GPU and measures
   the encoder speed of this PC). The PC also needs the Basler pylon USB driver: if pylon Viewer
   is installed, it is already there.
2. Start the program. The camera connects and the live view appears by itself.
3. Pick the folder, name, Video format and resolution, optionally draw an ROI, then press
   **START RECORDING**.
4. After STOP, leave the program open until "waiting 0". If it is closed earlier, it finishes
   the rest by itself at the next start.

Everything you set (folder, exposure, gain, fps, resolution, ROI, max duration, chunk length,
video format) and the measured encoder speed are remembered in `app\recorder_settings.json`.

## For the maintainer

| Task | Command |
|---|---|
| Run from the conda env | `conda activate basler` then `python basler_ir_recorder.py` |
| Check a PC (and measure encoder speed) | `python basler_ir_recorder.py --self-check` |
| Finish leftover chunks / joins headless | `python basler_ir_recorder.py --recover <folder> [--mixed ask\|cpu\|keep]` |
| Try codec settings on real footage | `python basler_ir_recorder.py --bench <chunk.mkv or .raw> [--frames 900]` |
| Check the capture timing of a finished recording | `python basler_ir_recorder.py --timing-report <recording folder or a folder of them>` |
| Build the portable folder + zip + Setup.exe | `powershell -ExecutionPolicy Bypass -File build_portable.ps1` (needs internet + uv, on the build PC only) |
| Refresh only the program in an existing build (+ zip + Setup.exe) | `build_portable.ps1 -AppOnly` |

Pinned library versions are in `requirements.txt`. The portable runtime is a standalone CPython
3.13 from uv. Packages are installed into it with `uv pip install --target`, and ffmpeg comes
from the `imageio-ffmpeg` wheel.

## Work done by the camera, not the PC

| Step | Where |
|---|---|
| Resolution reduction (binning 2x2 Average by default; Full / Half / Quarter selectable) | camera FPGA |
| ROI crop | camera |
| Frame ID, exposure-start timestamp, exposure, gain, payload CRC per frame | camera (chunk data) |
| LUT, gamma, contrast, brightness, digital shift | forced neutral, so pixels are raw sensor values. pylon Viewer had left a LUT enabled. |
| Auto exposure / auto gain | forced OFF, then **read back**. The program refuses to run if the camera keeps any automatic adjustment on. |

**Brightness is fixed.** The exposure and gain that the camera stamps into every frame are checked
continuously. The status line shows them (`Camera exposure 10000 us, gain 0.0 dB - FIXED`). Any
change nobody asked for is counted, logged to `events.csv` and shown in a red banner.

The live view shows the recorded values with a fixed, user-chosen "View brightness" (x1 ... x16,
screen only). It is never re-stretched per frame. Before v5.2 it auto-stretched each frame (1-99 %),
so moving the camera made the picture brighter or darker although the recording was unaffected.
Red pixels in the live view are recorded values of 255 (clipped): lower the exposure until they
are gone.

This camera has no compression, decimation or scaling (it is a Basic model). The PC side is a
thin Python layer, with all heavy work done by compiled code (pylon driver, numpy, hashlib,
ffmpeg). Measured host CPU for acquisition + copy + MD5 + disk write: **1 % of the CPU at Half
resolution** (4 % at full resolution). A C rewrite would save at most that, so the program stays
in Python. The CPU-heavy part is ffmpeg, which is already compiled C.

## How frames are saved

```
camera -> pylon driver buffers (~256 MB, sized per resolution)
  -> RAM buffer (reserved and locked in RAM at START RECORDING)
  -> written IMMEDIATELY to <recording>\raw_staging\chunk_NNNNN.raw, metadata + MD5 row with it,
     fsync every 5 s
  -> ffmpeg (low priority; paused while the disk writer needs the disk):
     RAW -> H.265 / H.264 / FFV1 chunk MKV -> decoded again -> every frame checked
     (H.265/H.264: RAW MD5 = acquisition MD5, decoded frame vs RAW PSNR / bias;
      FFV1: decoded MD5 = acquisition MD5)
  -> MKV flushed to disk -> only then the RAW chunk is deleted
  -> recording finished + every chunk verified:
     chunks joined by stream copy (no re-encode) into <recording>.mp4 (.mkv for FFV1);
     every packet hash of the joined file must equal the chunks' -> only then chunks deleted
```

Only recordings made with v5.3 or later are joined; older recordings are never touched.
A chunk that failed its check, or a RAW that differs from its acquisition MD5, stops the join:
the chunks then stay as they are.

## What happens when something fails

| Failure | What the program does | Is anything lost? |
|---|---|---|
| Little RAM (8 GB PC) | The RAM buffer is reserved and locked when recording starts: min(1 GB, 25 % of free RAM). If there is not even enough for a minimal buffer, recording refuses to start with a clear message. It never runs out mid-way. | No |
| RAM gets low during recording | Locked buffer pages cannot be swapped out. Encoding uses its own small memory (~100 MB) and reads the RAW chunks from disk, not RAM. | No |
| Disk briefly slow (fsync, antivirus) | Driver buffers + camera memory + RAM buffer absorb it. **Measured: a 30 s complete disk freeze at an arena ROI lost 0 frames.** | No |
| Disk too slow for a long time | When all buffers are full, the camera must drop frames. They are **counted exactly** (camera FrameID) and logged with time in `events.csv`. | Yes, but counted |
| Encoder slower than the camera (slow PC) | Finished RAW chunks wait on disk. The encoder works through them during and after the recording, and the window shows "waiting N". Before START the extra disk space is computed from the measured speed; recording refuses to start if it does not fit. | No |
| A chunk fails its quality check | Retried once; then its RAW is kept, flagged CRITICAL, and the recording is not joined. | No |
| GPU encoder fails (driver reset, GPU missing after moving the folder ...) | Tried once more on the GPU, then you are asked: CPU for the rest (one merged video, tagged MIXED-ENCODERS), try again, or keep the RAW. Unanswered for 3 min while recording -> CPU. | No |
| Program closed / crash during the join | The chunks are deleted only after the joined file is verified, so they are still there. The next start joins again. | No |
| Program closed before encoding finished | Closing asks to wait. If it is closed anyway, the next start finishes everything automatically. | No |
| Program crash, PC freeze, power cut | Every frame already written is on disk (at most the last 5 s are at risk on a power cut). The next start finishes the unfinished chunks automatically. A torn half-frame at the end is ignored. | ≤ 5 s on a power cut, otherwise no |
| Disk full | The writer keeps retrying while frames wait in RAM. A red banner says "free space". | No, if space is freed before the buffers fill |
| Camera unplugged / USB glitch | Reconnects automatically every 2 s with the same settings. Recording continues in a new chunk, and the outage is logged. | Only the frames while unplugged (logged) |
| Corrupted RAW on disk | Detected (MD5 mismatch). That RAW chunk is kept, not deleted, and flagged CRITICAL. | No |
| Windows Update restart | Warned about before recording if a restart is pending. Pause updates before long sessions. | Possible: pause updates |

The program also blocks Windows sleep / hibernation while recording or encoding and holds a
shutdown while recording (see "Sleep, hibernation, shutdown"). It refuses a second copy of
itself, so double-clicking twice is harmless.

## Lost frames are counted, never hidden

Measured on this camera: when the PC falls behind, the camera drops frames internally, and the
transfer counter (BlockID) **stays continuous**. v5.0 counted BlockID gaps and would have shown
0 lost. v5.1 counts **camera FrameID** gaps (assigned at acquisition), and cross-checks them
against the camera's own dropped-frame counter. In a forced test, 883 dropped frames were
detected = 883 reported by the camera.

The status line `LOST n: in camera / USB / incomplete / unwritable` and `events.csv` give the
count, the cause and the time. USB link errors from the camera are shown too: if they rise,
change the port or cable.

## When was each frame taken (v5.4)

Windows is not a real-time operating system. Under load the moment the **PC** sees a frame moves
by 3-50 ms or more, so any timing taken from the PC clock is worth no more than that. The camera
is the clock instead:

* The camera latches its **own hardware timestamp at exposure start** and sends it with the
  frame (`ChunkTimestamp`, 1 tick = 1 ns on this USB3 camera). Nothing the PC does can move it.
* Every frame's time is written to the metadata CSV while recording:
  `frame_time_ns` / `frame_time_utc`. It is the camera's timestamp mapped onto real-world time
  by **one anchor per segment**: the first frame of a segment pins the camera's tick counter to
  the PC wall clock at that frame, and every later frame of the segment is placed by the camera's
  own clock from there. So the absolute position of a segment carries the PC clock's one-off
  error at that one frame (milliseconds, once), while every **interval** inside it is
  camera-accurate and does not accumulate. A camera reconnect restarts the camera's counter, so
  a new segment is anchored there (visible in `events.csv` as `clock_anchor`).
* `host_latency_us` in the same CSV is how late the PC was for that frame. It is a diagnostic of
  system load only; nothing uses it. This is the column that jumps around under load, and seeing
  it jump while `frame_time_ns` stays regular is the proof that the timing is not the PC's.
* The frame's exposure midpoint, if an analysis needs it, is
  `frame_time_ns + exposure_us * 1000 / 2` (`exposure_us` is in the CSV per frame).
* Frames the PC never received are counted from the camera's **FrameID**, not guessed from
  timing, and the video is never padded or renumbered.

**The video file's own clock.** A camera's crystal is not exactly 30.000000 Hz; a typical part is
tens of ppm off, which is seconds per hour. When the recording is joined into one file, the
whole session's camera timestamps are read and the video is given the frame rate the camera
**actually** ran at (`measured_fps` in `recording_summary.json`), to the microsecond, by a stream
copy - no re-encode, and the packet-by-packet proof is unchanged. The video's duration then
matches the real elapsed time instead of drifting away from it.

That grid is still a grid: it cannot express a dropped frame or a camera reconnect. ffmpeg's
command line cannot put an arbitrary per-frame time list into a stream copy (its `setts` filter
computes times from a formula only), so the exact per-frame times stay in the CSV, plus a
`<recording>_timestamps_v2.txt` (Matroska v2 timestamp file). If the capture was not
constant-rate, the recorder says so in the log and leaves a
`REAL FRAME TIMES - READ ME.txt` with the one command that makes a frame-exact video:

    mkvmerge -o <recording>_realtime.mkv --timestamps 0:<recording>_timestamps_v2.txt <video>

(MKVToolNix, lossless remux. Optional: for most analysis the CSV is what you want anyway.)

**Checking a finished recording**, at any time, on any PC, with only the folder:

    python basler_ir_recorder.py --timing-report <recording folder>

writes `timing_report.txt` + `timing_report.json`: measured frame rate and drift vs nominal,
camera-vs-PC clock drift, frame-interval jitter (worst, 99th percentile, sd), every dropped frame
with its FrameID range and UTC time, and one line per segment. It needs nothing but the metadata
CSVs, so it also works on a copy of the folder and on a recording that was never joined. Point it
at a folder of recordings to do all of them.

**Not done yet: other devices in the rig.** The mapping above is exact inside this one camera's
world. A DAQ, a stimulus box or a second camera have their own crystals and drift from it by tens
of ppm. The intended route, when the rig needs it, is hardware, not software: set the camera's
`Line out` to `ExposureActive` and record that pulse train on a spare DAQ input (one pulse per
frame = one CSV row, aligned with no clock fitting at all), or run the camera as a trigger slave
from the rig's master clock. The per-frame camera timestamps recorded now are what makes either
possible later; nothing has to be re-recorded. See the comment block above `TIMEBASE_HZ` in
`basler_ir_recorder.py`.

## Sizes (30 fps)

| Resolution | RAW rate | 5-min RAW chunk | 8 h FFV1 (dark ... bright, noisy) | 8 h H.265 CRF 20 |
|---|---|---|---|---|
| Full 2064 x 1552 | 96 MB/s | 29 GB | ~340 ... 1400 GB | ~4 ... 30 GB |
| **Half 1032 x 776 (default)** | **24 MB/s** | **7.2 GB** | **~80 ... 350 GB** | **~1 ... 8 GB** |
| Quarter 516 x 388 | 6 MB/s | 1.8 GB | ~20 ... 90 GB | ~0.3 ... 2 GB |

H.265 figures are from synthetic frames (static arena + moving animal, sensor noise sigma 2-3
grey levels); real footage must be measured with `--bench`. Noise drives the size: lower gain
and more IR light give smaller files. An arena ROI reduces everything further. The window shows
the estimate for the current settings, and the measured value after the first chunk. While
recording, ~3 RAW chunks of extra temporary space are needed (more if the PC is slow, see above).

Encoder speed (convert + full check) at Half resolution on the development laptop (Ryzen 7
3750H, 4 cores): FFV1 ~96 fps, H.264 `faster` ~59 fps, H.265 ~15-40 fps depending on noise and
load. H.265 on a weak PC may not keep up live; the program then uses the disk as the buffer
(see "Slow recording PC"). `CHECK this PC.bat` measures it on the recording PC.

## Files in a recording folder

| File | Content |
|---|---|
| `<recording>.mp4` (`.mkv` for FFV1) | the whole recording, one file (after the join); `<recording>_MIXED-ENCODERS.mp4` + `MIXED-ENCODERS - READ ME.txt` if the GPU failed and the CPU took over |
| `<recording>_metadata.csv` | per frame: `session_frame_index` (frame number in the video), chunk, `encoder`, `encoder_quality`, `decoded_md5` (MD5 of that frame decoded from the video), camera FrameID, BlockID, camera timestamp, **`frame_time_ns` / `frame_time_utc` (when the frame was taken - see "When was each frame taken")**, PC UTC + monotonic time, `host_latency_us`, exposure, gain, CRC result, ROI offset, segment, MD5 of the RAW frame at acquisition |
| `timing_report.txt`, `timing_report.json` | measured frame rate, clock drift, capture jitter, every dropped frame. Written by the join, and by `--timing-report`. |
| `<recording>_timestamps_v2.txt` | every frame's real time as a Matroska v2 timestamp file (apply with `mkvmerge --timestamps` for a frame-exact video) |
| `REAL FRAME TIMES - READ ME.txt` | only when the capture was **not** constant-rate: what that means and how to get a frame-exact video |
| `chunk_NNNNN.mkv`, `chunk_NNNNN_metadata.csv` | the same, per 5-minute chunk, until the join (then deleted) |
| `chunk_NNNNN_info.json` | camera settings, chunk geometry, codec + settings, verification record (PSNR min / mean, worst frame for H.265 / H.264). Kept. |
| `events.csv` | lost frames (cause, FrameID range), camera lost/reconnected, USB errors, stop reason |
| `recording.log`, `session.json`, `recording_summary.json` | log, settings at start, totals at end, `joined` record |
| `raw_staging\` | frames not yet converted. Disappears by itself when finished. Do not delete. |

Camera FrameID gaps (lost frames) stay visible in the CSV: video frames are never renumbered or
padded. Independent check of an FFV1 video: `ffmpeg -i video.mkv -f framemd5 -` prints the same
MD5s as the CSV. For H.265 / H.264 the CSV MD5 is that of the RAW frame (the video is not
bit-exact).

## Windows setup checklist (once per recording PC)

1. Camera on a USB3 port of the PC itself, no hub.
2. Power plan: High performance. Sleep = Never on AC power. "Turn off hard disk after" = Never.
   USB selective suspend = Disabled. Laptops: "When I close the lid" = Do nothing (on charger).
3. Windows Security -> Exclusions: add the recordings folder. Otherwise Defender re-reads every
   multi-GB chunk.
4. Before long sessions: Settings -> Windows Update -> Pause updates.

## Settings in the code (top of `basler_ir_recorder.py`)

| Constant | Default | Meaning |
|---|---|---|
| `DEFAULT_BINNING`, `DEFAULT_BINNING_MODE` | 2, Average | default resolution (in camera) |
| `DEFAULT_MAX_DURATION` | 05:00:00 | first-run safety stop (then remembered) |
| `DEFAULT_CHUNK_MINUTES`, `MIN_CHUNK_MINUTES` | 5, 5 | chunk length and its minimum |
| `FSYNC_INTERVAL_S` | 5 | max seconds at risk on a power cut |
| `PYLON_BUFFER_BYTES` | 256 MB | driver buffers (count = this / frame size, 50-600) |
| `POOL_AUTO_MAX_BYTES`, `POOL_AUTO_FREE_RAM_FRACTION` | 1 GiB, 25 % | auto RAM buffer |
| `NO_FRAME_STALL_S` | 3 | no frame for this long = stall -> reconnect |
| `DEFAULT_CODEC` | H265 | default video format (H265 / H264 / FFV1) |
| `H265_CRF`, `H264_CRF` | 20, 20 | constant quality (lower = closer to RAW, bigger) |
| `GOP_FRAMES` | 60 | keyframe interval (2 s at 30 fps) |
| `MIN_FRAME_PSNR_DB`, `MAX_MEAN_BIAS` | 30, 1.0 | a chunk with any frame below / above is rejected, RAW kept |
| `PRESET_SPEED_MARGIN`, `DEFAULT_PRESET` | 1.5, faster | preset choice from the measured speed / if never measured |
| `GPU_ENCODERS`, `GPU_QUALITY` | NVIDIA, Intel, AMD | GPU encoders tried (in this order) and their quality values |
| `MIXED_ASK_TIMEOUT_S` | 180 | GPU failed while recording: unanswered question -> CPU |

Logs: `logs\session_*.log` next to the program. A hard crash leaves its traceback in
`logs\crash_faulthandler.log`.
