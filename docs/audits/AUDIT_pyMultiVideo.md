# Audit: pyMultiVideo vs Basler IR Recorder v5.4

Audited 2026-12-02. Sources: https://pymultivideo.readthedocs.io/en/latest/ (landing, installation,
GUI, camera-api pages) and https://github.com/pyMultiVideo/code (README, root listing,
requirements.txt). The docs site is small: no configuration, encoding-internals, file-format,
troubleshooting or changelog page exists. `camera_api/generic_camera.py` returned HTTP 503, so the
`FrameData` / `GenericCamera` signatures below are from prose, not from the source.

## What pyMultiVideo is

PyQt6 + pyqtgraph GUI, multi-camera (tested: 6 FLIR Chameleon 3 at 60 fps), vendor-agnostic camera
layer (`camera_api/spinnaker.py`, `camera_api/ximea.py`, each subclassing `GenericCamera`), ffmpeg
as an external process on PATH, MicroPython board as frame-trigger clock. GPL-3.0, Windows only,
installed by `git clone` + conda env `pmv` (Python 3.10, PySpin wheel). ~355 commits, 2 stars.

Its design centre is **many cameras locked to one clock**. Ours is **one camera, every frame proven**.
Different problems, so most of its machinery is not applicable.

## Where we are already ahead — do not import

| Area | pyMultiVideo | Us |
|---|---|---|
| Frame integrity | none; frames go camera → ffmpeg stdin | RAW staging + per-frame MD5 at acquisition, decode-and-verify every frame (PSNR/bias or MD5), RAW deleted only after proof, packet-hash proof of the join |
| Crash / power-cut recovery | not documented | `raw_staging`, fsync every 5 s, auto-finish on next start, torn-frame handling |
| Encoder quality | CRF 28 default, `fast` | CRF 20, preset chosen from measured PC speed, `--bench` on real footage |
| GPU | "NVENC always used if available" | real test-encode + full verification before NVENC/QSV/AMF is offered; mid-recording GPU failure → ask → mixed-encoder merge with tags, ranges, CSV columns |
| Backpressure | warns "FFMPEG buffer overflow", tells user to reduce fps | disk as buffer, encoder runs behind, pre-flight disk-space check, refuses to start if it will not fit |
| Dropped frames | frame-number gaps | camera FrameID gaps cross-checked against camera's own drop counter (validated: 883 = 883), cause split into camera/USB/incomplete/unwritable, logged with time |
| Timing | "timestamp should be extracted from camera metadata if available" | ChunkTimestamp at exposure start, per-segment anchor to wall clock, `measured_fps` remux, v2 timestamp file, `--timing-report` |
| Resolution reduction | `Downsampling Factor` applied by ffmpeg at save | 2×2 Average binning in the camera FPGA (less noise, less USB, less CPU) |
| Deployment | clone + conda + manual SDK wheels + manual ffmpeg on PATH | offline Setup.exe / portable zip, bundled CPython + ffmpeg, upgrade-safe |
| Power management | nothing | blocks sleep/hibernate, holds shutdown, logs `pc_sleep`/`pc_resume`, battery banner |

Their "camera buffer overflow" / "ffmpeg buffer overflow" split is a good *wording* for warnings. That
is the only thing in this table worth copying, and it is cosmetic.

## Worth integrating — ranked

### 1. Per-frame TTL / GPIO state in the chunk data — HIGH, cheap

pyMultiVideo's `FrameData` carries **GPIO state alongside image, timestamp and frame number**, and the
live overlay shows pin state. That is exactly the behaviour-rig link our README lists as "not done yet".

Our `_enable_chunks()` (`basler_ir_recorder.py:4274`) hardcodes six selectors:

```
("Timestamp", "FrameID", "ExposureTime", "Gain", "PayloadCRC16", "CRCChecksum")
```

The ace 2 exposes more. Probe `enum_values(cam, "ChunkSelector")` on the real camera and, if present,
enable `LineStatusAll` (and `CounterValue` / `SequencerSetActive` if offered). `LineStatusAll` stamps
the state of every camera I/O line **into the frame itself**, latched by the camera, not the PC. Wire
the behaviour box's TTL to `Line1` and every frame's CSV row then carries the rig's state with
camera-clock accuracy and zero clock fitting — no DAQ, no second device, no re-recording.

Work: one list extension in `_enable_chunks`, one CSV column, one live-view indicator. The risk is only
that the selector is absent on this model — the existing `if sel not in avail: continue` already handles
that.

### 2. Camera as trigger slave, with a cheap master — MEDIUM, real hardware work

pyMultiVideo's frame clock is a **MicroPython board (pyBoard v1.1 / Tiny2040) pulsing a pin over USB
serial**, with GUI settings `Port` / `Pin` / `Frequency` / `Enable`, and `External Trigger` per camera
choosing pulses vs the camera's internal timer. Pulse output is paused while start/stop is issued, so
all cameras see the same pulse set.

This is a working, ~£10 implementation of route 2 in our `TIMEBASE_HZ` comment block
(`basler_ir_recorder.py:2384`). If the rig ever needs the camera locked to a master clock, this is the
pattern to copy: `pyserial` + a 4-line MicroPython timer script, and set `TriggerMode=On`,
`TriggerSelector=FrameStart`, `TriggerSource=Line1`.

Caveat: our code currently *asserts* `TriggerMode=Off` and refuses to run otherwise
(`basler_ir_recorder.py:4212`, `:4255`). That check exists to stop a stale pylon Viewer setting silently
halving the frame rate, and it must stay the default. Triggered mode would be an explicit opt-in with
its own pre-flight (pulse present? rate matches? dropped-pulse counting?). Also note: in triggered mode
`AcquisitionFrameRate` no longer defines the rate, so `measured_fps` and the CFR check need rethinking.

Do not do this until the rig actually has a second device to sync to. Item 1 covers most cases without it.

### 3. Subject ID as a first-class field — LOW, cheap, real daily value

pyMultiVideo requires a **Subject ID before Record is enabled**, builds the filename from subject +
start datetime, and stores active cameras + subject IDs + data directory in a JSON **experiment config**
in `/experiments` (Save / Save as / Load).

We have a single free-text name (`sanitize_name`, `basler_ir_recorder.py:924`) that lands in the folder
name and nothing else. Adding a separate `subject_id` field — required, written to `session.json` and as
a CSV/summary column, part of the folder name — makes recordings self-identifying when a folder is
copied or renamed. The "Record disabled until subject is set" rule is worth copying verbatim; it is the
kind of mistake that is only found months later.

Their saved-experiment JSON is a weaker version of our `recorder_settings.json`, except that it is
**per-experiment and loadable**, not one global file. Worth considering if the rig runs more than one
protocol on the same PC.

### 4. Vendor abstraction layer — LOW, skip for now

`GenericCamera` + `list_available_cameras()` + `initialise_camera(serial)` per vendor module is clean,
and it is how they support FLIR and Ximea from one GUI. Our pylon calls are spread through the file.
Only worth the refactor if a non-Basler camera actually arrives; a 326 KB single-file program being
rewritten for a hypothetical is a bad trade.

### 5. Keyboard shortcuts — trivial

`ctrl+M` maximise (hides controls), `ctrl+F` full screen, `esc` exits either. We have F11/Esc in the
pop-out. Adding a controls-hidden maximise to the main window is a few lines.

## Not applicable

Multi-camera layout (`Cameras` / `Columns`), `Control All`, per-camera table, cross-camera trigger
pausing, BlackFly beta-firmware requirement, PySpin/Ximea install chain, conda deployment.

## Known-unknowns in their docs

Container format, exact ffmpeg command line, metadata file name/schema, timestamp source (camera vs
host) and resolution, how GPIO is written to disk, threading/queue design, free-space and throughput
checks, crash recovery, logging. If item 1 or 2 is pursued, read `camera_api/generic_camera.py` and
`GUI/` directly — the docs will not answer it.

## Recommended order

1. Probe `ChunkSelector` on the real camera; enable `LineStatusAll` if present; add the CSV column and
   a live-view indicator. (item 1)
2. Add `subject_id`. (item 3)
3. Leave trigger-slave mode on the shelf with this document as the design note. (item 2)
