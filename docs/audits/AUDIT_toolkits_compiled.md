# Compiled audit: four behaviour-video toolkits vs Basler IR Recorder v5.4

Audited 2026-12-02. Companion to [AUDIT_pyMultiVideo.md](AUDIT_pyMultiVideo.md) (pyMultiVideo in full
detail). This document adds PyVAQ, JARVIS AcquisitionTool and REVEALS, compiles everything into one
table, and turns the two accepted decisions into design notes:

- **TTL triggering: yes, serial-connected Arduino** → [section 4](#4-design-note-arduino-ttl-trigger)
- **Multi-camera: yes, both synced and independent modes** → [section 5](#5-design-note-multi-camera)

---

## 1. The four toolkits in one line each

| Toolkit | What it is | Camera SDK | Clock source | Relevance to us |
|---|---|---|---|---|
| **pyMultiVideo** | PyQt6 multi-camera GUI, 6× FLIR @ 60 fps | PySpin / Ximea, `GenericCamera` layer | **MicroPython board over USB serial** (pyBoard v1.1, Tiny2040) | **High** — closest to what we want to build |
| **PyVAQ** (Goldberg Lab) | tkinter, multi-process audio+video acquisition for songbird work | PySpin (+ OpenCV, NanEye, Aptina) | **NI USB-6002 DAQ**, two counter outputs | **Medium** — best process architecture, wrong hardware |
| **JARVIS AcquisitionTool** | C++/Qt 12-camera markerless-mocap rig | Spinnaker (FLIR only) | **Arduino Uno**, firmware in a separate repo | **Medium** — the Arduino wiring precedent, little else |
| **REVEALS** (Cruz-Martin Lab) | tkinter rodent-behaviour recorder, ~1000 lines | simple_pyspin | none (an LED blinks in frame) | **Low** — cautionary example |

None of them is Basler/pylon. None has frame verification. None has crash recovery. Our v5.4 is ahead
of all four on integrity, timing and deployment; what they have that we do not is **hardware sync** and
**multiple cameras**, which is exactly the two items now accepted.

---

## 2. Compiled feature matrix

Legend: ✔ present · ~ partial/undocumented · ✘ absent · **bold** = we should take it

| Capability | pyMultiVideo | PyVAQ | JARVIS | REVEALS | **Us (v5.4)** |
|---|---|---|---|---|---|
| **Sync / trigger** |
| Hardware frame trigger | ✔ MicroPython pin pulse | ✔ NI DAQ counter → camera GPIO | ✔ Arduino pin 6 → all cameras | ✘ (LED in frame only) | ✘ `TriggerMode` asserted Off |
| Serial microcontroller | ✔ pyserial, `Port`/`Pin`/`Frequency`/`Enable` | ✘ (DAQ, nidaqmx) | ✔ Arduino over USB, device "0043" | ~ sketch exists, **Python never opens the port** | ✘ |
| **Trigger pause on start/stop** | **✔ pulses paused while each camera is armed** | ✔ barrier + shared `startTime` | ✘ free-running, no handshake | ✘ | ✘ |
| Trigger-count / missed-pulse audit | ✘ | ✘ | ✘ | ✘ | ✘ → **design in §4** |
| Per-frame GPIO/TTL state | ✔ in `FrameData`, shown in overlay | ✔ `DigitalAcquirer` (separate stream) | ✘ | ✘ | ✘ → **ChunkLineStatusAll, §4.4** |
| Audio on the same clock | ✘ | **✔ audio clocked off the same DAQ channel** | ✘ | ✘ | n/a |
| **Multi-camera** |
| Multiple cameras | ✔ 6 tested | ✔ 2 processes per camera | ✔ 12 in example rig | ✔ multiprocessing Pool | ✘ |
| Hardware-synced mode | ✔ | ✔ | ✔ | ✘ | ✘ → **§5** |
| **Independent per-camera start/stop** | ✘ (global `Control All`) | ✘ (collective; per-camera *write enable* only) | ✘ (one record button) | ✘ (one Record starts all) | ✘ → **§5, and nobody else has it** |
| Per-camera settings | ✔ table row per camera | ✔ keyed by serial | ✔ active camera + "Setup All" | ✔ | n/a |
| GPU encode session cap | ✘ | **✔ `maxGPUVEnc`, default 3** | ✘ | ✘ | ✘ → **needed in §5** |
| **Integrity and timing** |
| Frame verification after encode | ✘ | ✘ | ✘ | ✘ | **✔ PSNR/bias or MD5, every frame** |
| RAW staging + crash recovery | ✘ | ✘ | ✘ | ✘ | **✔** |
| Dropped-frame accounting | ~ frame-number gaps | ~ log warnings only | ~ `frame_id` ±2 known bug | ✘ none | **✔ FrameID gaps + camera drop counter** |
| Camera hardware timestamps | ~ "if available" | ✘ not verified | ✘ not documented | ✘ `time.time()` after pull | **✔ ChunkTimestamp at exposure start** |
| Real frame rate / drift correction | ✘ | ✘ | ✘ | ✘ **fps hard-coded 30 in writer** | **✔ `measured_fps` remux + `--timing-report`** |
| **Writing** |
| Codec | h264/h265, CRF 28, `fast` | libx264 CRF 23 / `h264_nvenc` cq 32, rawvideo on stdin | online JPEG → AVI, post-hoc x265 | `cv2.VideoWriter` mp4v | H265/H264 CRF 20 / FFV1, preset from measured speed |
| Chunking | ✘ | ✔ 20 s continuous chunks | ✘ | ✔ every 1000 frames | ✔ 5 min + verified join |
| Container | not stated | .avi | .avi | .mp4 | .mp4 / .mkv |
| **Operation** |
| Subject/session field | **✔ Subject ID required before Record** | ✘ | ✘ (one free-text name) | ~ animal name → folder | ✘ free-text name only |
| Config save/load | ✔ JSON in `/experiments` | **✔ `.pvs` JSON + `startup_settings.ini`** | ✔ presets + camera `UserSet0/1` | ✘ nothing persists | ✔ one global `recorder_settings.json` |
| Scheduled start/stop | ✘ | ~ `scheduleStartTime` (**README: does not work**) | ✘ | ~ fixed record duration | ✘ |
| Pre-trigger ring buffer | ✘ | **✔ `acquisitionBufferSize`, 20 s** | ✘ | ✘ | ✘ |
| Event-driven recording | ✘ | **✔ audio-triggered, hi/lo thresholds** | ✘ | ✘ | ✘ |
| Install | clone + conda + manual SDK | clone + conda + NI-DAQmx | MSI / .deb | conda + Google-Drive .exe | **offline Setup.exe / portable zip** |
| License | GPL-3.0 | not determined | LGPL-2.1 | none found | — |
| Activity | 355 commits, 2★ | 733 commits, 0★, last Jun 2026 | 149 commits, 21★ | 23 commits, 4★ | — |

---

## 3. Compiled take-list, ranked

### Accepted, to build

**A1. Arduino TTL trigger (serial).** §4. Precedents: pyMultiVideo (serial protocol + GUI fields +
start/stop pulse pause), JARVIS (wiring, one pin to all cameras, exposure < frame period rule).

**A2. Multi-camera, synced + independent.** §5. No existing toolkit offers independent per-camera
start/stop — that half is ours to design.

### Cheap wins, independent of A1/A2

**B1. `ChunkLineStatusAll`** — per-frame TTL state latched by the camera (carried over from the
pyMultiVideo audit; becomes more valuable once A1 exists).

**B2. Subject ID as a required field**, Record disabled until set (pyMultiVideo).

**B3. GPU encode session cap** (`maxGPUVEnc`, PyVAQ) — needed before A2 ships, consumer NVENC caps
concurrent sessions.

**B4. Per-experiment config files** instead of one global settings file (pyMultiVideo `/experiments`,
PyVAQ `.pvs` + `startup_settings.ini`). Lets one PC run two protocols without re-typing.

**B5. Buffer / latency panel** — per-camera buffer fill bar and host latency readout (JARVIS
"Performance" tab). We already log `host_latency_us`; showing it live turns it into an operator tool.

### Worth considering later

**C1. Pre-trigger ring buffer + event-triggered recording** (PyVAQ `acquisitionBufferSize`,
`AudioTriggerer`). With A1 in place the trigger source would be a TTL from the behaviour box rather
than audio. Changes the RAW-staging contract, so not now.

**C2. Scheduled start/stop.** PyVAQ documents its own as broken; worth doing properly if unattended
overnight runs become routine.

**C3. Vendor abstraction layer** (pyMultiVideo `GenericCamera`). Still not worth it for one vendor.

### Explicitly rejected

- NI-DAQ as the clock (PyVAQ) — the Arduino decision supersedes it; a USB-6002 is ~20× the cost.
- Online JPEG → AVI → post-hoc transcode (JARVIS) — two lossy steps, no verification.
- `cv2.VideoWriter`, software `time.time()` timestamps, hard-coded fps (REVEALS) — strictly worse than
  what we have.
- Audio acquisition (PyVAQ) — not in scope for this rig.

---

## 4. Design note: Arduino TTL trigger

### 4.1 Why an Arduino improves sync even though its crystal is worse

The ace 2's crystal is good to tens of ppm; an Arduino Uno's is no better, and clone boards with
ceramic resonators are far worse (±0.5 %). So the Arduino does **not** make the frame rate more
accurate — and that is not the point. The point is that **one clock drives everything**: camera frames
and behaviour-box events are then counted off the same oscillator, so its error is common-mode and
cancels exactly. Drift between camera and rig, which is what §"When was each frame taken" in the README
calls out as unsolved, goes to zero by construction.

Board choice follows from that: anything with a real crystal is fine, and an RP2040 (Pico, Tiny2040) or
Teensy is preferable to an Uno — hardware timers with ns resolution, native USB serial, 3.3 V logic,
~£4. pyMultiVideo already runs on exactly this class of board. If the rest of the rig already has a
master clock, the Arduino becomes a slave/repeater instead and the same wiring applies.

### 4.2 Camera side (must be verified on the real a2A2048-114umBAS)

Nodes to set, as an explicit opt-in mode:

```
LineSelector      = Line1          # opto-isolated input on the ace 2 I/O connector — VERIFY the line name
LineMode          = Input
TriggerSelector   = FrameStart
TriggerMode       = On
TriggerSource     = Line1
TriggerActivation = RisingEdge
ExposureMode      = Timed
ExposureTime      < 1/f_trigger    # JARVIS's rule; enforce in pre-flight
AcquisitionFrameRateEnable = False # the node no longer defines the rate
```

Run a probe on the real camera before writing any of this — `enum_values(cam, "LineSelector")`,
`"TriggerSource"`, `"ChunkSelector"` — and record the result. JARVIS uses `Line3` because that is FLIR's
naming; Basler numbers its lines differently, and guessing here wastes a day.

**Consequences in our code, all of which must be handled:**

- `basler_ir_recorder.py:4212` and `:4255` assert `TriggerMode = Off` and refuse to start otherwise.
  That check exists to catch a stale pylon Viewer setting and **stays the default**; triggered mode
  flips a flag that changes the assertion to "must be On, with these exact sources".
- `_apply_fps()` becomes a no-op; the nominal rate comes from the Arduino.
- `measured_fps` and the CFR tolerance check (`CFR_TOLERANCE_FRACTION`) must compare against the
  **trigger** rate. The remux-to-measured-fps logic is unchanged and still correct — it now measures the
  Arduino's true rate, which is what the rest of the rig also ran on.
- Pre-flight must verify pulses are actually arriving before arming: start pulses, wait for N frames,
  fail loudly with "no trigger signal on Line1" rather than hanging.

### 4.3 Trigger-count audit — the thing no toolkit does

Enable a camera counter on the trigger event and put it in the chunk data:

```
CounterSelector   = Counter1
CounterEventSource = FrameTrigger   # VERIFY the enum value on this model
ChunkSelector     = CounterValue → ChunkEnable = True
```

Now each frame carries the index of the pulse that produced it. The Arduino independently streams its
own pulse count. Three numbers must agree at the end of a recording: Arduino pulses sent, camera
counter range, frames written. Any mismatch localises the loss — pulse never seen by the camera (wiring
/ exposure too long), frame produced but lost on USB, or frame lost on the host. This is a strictly
stronger drop audit than the FrameID-gap method we have now, and nothing in the four toolkits does it.

### 4.4 Behaviour-box TTL in

Two independent routes, both worth having:

1. **Camera-latched:** `ChunkLineStatusAll` stamps the state of the camera's I/O lines into each frame
   (item B1). Resolution = one frame. Zero extra wiring beyond the TTL line.
2. **Arduino-latched:** the Arduino watches the same TTL on an interrupt pin and streams
   `pulse_index, micros, pin_state` on every edge. Resolution = microseconds, and events between frames
   are kept.

Route 1 lands in the per-frame CSV we already write. Route 2 lands in a new `trigger_events.csv`.

### 4.5 Serial protocol sketch

Line-based ASCII, every command acknowledged, so a failure is loud:

```
host → ard   ID?                    ard → host   JSBASLERTRIG v1 <uid>
host → ard   RATE 30000             ard → host   OK RATE 30000      # milli-Hz, exact integer divisor
host → ard   ARM                    ard → host   OK ARM             # pulses off, counter zeroed
host → ard   RUN                    ard → host   OK RUN <micros>
             (streaming)            ard → host   P <n> <micros>     # one line per pulse
             (on TTL edge)          ard → host   E <n> <micros> <pins>
host → ard   STOP                   ard → host   OK STOP <n_total>
host → ard   STATUS                 ard → host   ST <running> <n> <micros> <rate>
```

Notes: generate pulses from a hardware timer ISR, never `delay()`. At 30 Hz the `P` stream is ~600 B/s
at 115200 — trivial, and it gives the independent pulse count §4.3 needs. Guard against the REVEALS
sketch's mistakes: it uses `Serial.readString()` (1 s timeout, whole-buffer compare) and its Python side
never opens the port at all.

### 4.6 Start/stop handshake

Copy pyMultiVideo's rule — **pulses are paused while cameras are armed or stopped**:

```
START:  STOP pulses → start grabbing on every camera → wait all READY → ARM (counter=0) → RUN
STOP :  STOP pulses → wait for the last in-flight frame → stop grabbing → read n_total
```

Frame *k* on every camera is then pulse *k*, with no clock fitting anywhere. JARVIS lacks this and tells
its users to eyeball whether the video lengths match.

---

## 5. Design note: multi-camera, synced and independent

### 5.1 The two modes

**Independent mode** — each camera free-runs on its own `AcquisitionFrameRate`, has its own START/STOP,
its own folder, its own subject ID, its own anchor to the wall clock. Cameras may start and stop at
unrelated times; one stopping does not touch another. Timing guarantees are exactly today's,
per camera. This is the mode no other toolkit offers.

**Synced mode** — all cameras in `TriggerMode = On` from the one Arduino (§4). One START arms every
camera and then starts the pulse train; one STOP ends it. Frame *k* is the same instant on every camera.
Per-camera start/stop is disabled while this mode is active, which must be visible in the UI, not just
enforced.

Mode is chosen before START and fixed for the recording, like the encoder.

### 5.2 Architecture change

Today's acquisition, staging, verification and join state is effectively global. The change is to make
one `CameraSession` object own all of it — camera handle, `raw_staging/`, chunk counter, metadata CSV,
events CSV, anchor, lost-frame counters, `session.json` — and to key everything by camera serial, as
PyVAQ does (`videoAcquireProcesses` / `videoWriteProcesses` dicts keyed by serial).

Output stays **one folder and one video file per camera**. Cross-camera alignment lives in the CSV
(pulse index in synced mode), never in a merged file. Resist side-by-side montage output — JARVIS and
PyVAQ both offer it and it destroys per-camera verifiability.

### 5.3 What must become shared, not per-camera

This is where a naive "run N copies of the recorder" fails:

| Resource | Today | With N cameras |
|---|---|---|
| RAM buffer | `min(1 GiB, 25 % free RAM)` | one pool **divided** across cameras; refuse to start if any camera's share is below the minimum |
| Encoder | one ffmpeg at a time | **one global encode queue**, N producers. Never N independent ffmpeg pools — that thrashes the CPU and inverts the backlog guard |
| GPU sessions | n/a | cap concurrent NVENC sessions (PyVAQ's `maxGPUVEnc`, default 3). Consumer cards limit concurrent encode sessions; exceeding it fails *mid-recording*, which is the worst time |
| Disk space pre-flight | one camera's estimate | sum over active cameras, including worst-case backlog |
| Disk throughput | measured once | N × RAW rate. At Half res that is 24 MB/s **per camera** — 4 cameras ≈ 96 MB/s sustained before encoding |
| `CHECK this PC` | single-camera encoder speed | must report how many cameras this PC can sustain at each resolution/codec |

The pre-flight refusal message should say which resource ran out and at how many cameras, not just
"not enough".

### 5.4 Failure isolation

The rule: **one camera's failure never stops another's recording.**

- Camera unplugged → that camera reconnects and opens a new segment (as today); others untouched. In
  synced mode it rejoins mid-pulse-train and its counter gap shows exactly which pulses it missed.
- Encoder backlog on one camera → shared queue drains it; others keep acquiring. The backlog guard
  applies to total staged RAW across all cameras.
- GPU dies → the existing ask/mixed-encoder path applies **per camera**, with one dialog, not N.
- Disk fills → red banner names it as a session-wide condition.

### 5.5 UI

- Camera strip or grid of live views, one selected for the big/pop-out view; per-camera settings table
  (name, serial, subject ID, exposure, gain, fps, ROI, state) in the style of pyMultiVideo's table.
- Per-camera START/STOP buttons plus a **Control All**; in synced mode the per-camera buttons grey out.
- Per-camera status line: state, recording time, lost frames, fps, buffer fill, `host_latency_us` (B5).
- Subject ID required per camera before its Record enables (B2).
- Recording names must not collide: `<subject>_<camera_name>_<timestamp>`.

### 5.6 Suggested build order

1. `CameraSession` refactor with **one** camera — no behaviour change, everything keyed by serial.
   Verification, recovery and `--timing-report` must pass unchanged. This is the real work.
2. Shared encode queue + RAM pool + GPU session cap (B3), still one camera.
3. Two cameras, independent mode. Pre-flight sums; failure isolation tested by unplugging one.
4. Arduino trigger (§4) on one camera, with the trigger-count audit (§4.3).
5. Synced mode = 3 + 4, plus the start/stop handshake (§4.6).

Steps 1–3 and step 4 are independent and could run in parallel. Step 4 needs the camera on the bench
and the line-name probe (§4.2) done first.
