# Technical details and formats

For a plain-language overview, start with [what camrec can do](FEATURES.md).
The details below describe implemented software and tested simulated-device
behavior. Physical camera, SyncLink, GPU, DAQ-file, and long-duration
qualification remain listed in the
[hardware checklist](HARDWARE_VALIDATION.md).

## Recording and camera control

| Feature | What it does |
| --- | --- |
| Desktop recording | Preview and pop out cameras, set subject ID and duration, record or stop each camera, save and load profiles, view recording state and live diagnostics. Setup exposes essentials; Advanced exposes schema settings and an idle-camera node browser. |
| Pop-out controls | A camera tile can move into its own window with Preview, Record, Stop, and Dock controls; closing the window returns it to the main view. |
| Live ROI crop | Drag over a live camera preview. The selected sensor rectangle is applied to the preview and next recording, and is shown in Setup. Camera read-back determines the exact accepted area. |
| Starter presets | The GUI includes FFV1 exact-image and H.265 8-bit compact-video presets. Built-in model descriptors cover selected Basler and FLIR variants; users can add more descriptors and save experiment profiles. |
| Preview appearance | Per-camera brightness, contrast, and gamma are applied only when rendering the GUI preview. They do not enter the frame writer or camera settings. A tile notice marks an adjusted preview. |
| Headless recording | `camrec record --profile PROFILE --output FOLDER` runs the same recorder from a TOML profile. |
| Multiple cameras | A session can hold independent cameras or a synchronised group from one vendor. Camera locks prevent two camrec processes from taking the same device. |
| Group frame rate | A SyncLink group's `rate_hz` overrides each member's independent `fps`; the GUI shows the shared rate and disables the per-camera rate field for selected group members. |
| Duration and rotation | Free run, fixed duration up to 24 hours, and optional continuous rotation into successive verified parts. |
| Camera models | Built-in Basler and FLIR descriptors plus a user model library. Probe and qualification commands identify supported controls and line roles. |
| Capacity preflight | Estimates disk, USB, RAM, CPU, encoder, and verification load for configured cameras. Hard limits refuse a start; other warnings can be explicitly accepted and are recorded. |
| Camera routes | Basler through pypylon or GenTL; Teledyne FLIR through a separately installed Spinnaker GenTL producer. No camera SDK is bundled. |

The camera must provide a supported single-frame image stream. The recorder
requests fixed exposure and gain and records the values read back from the
camera. Model-specific trigger and electrical roles are gated by descriptor
qualification; an unknown model can still be tried for basic recording.
FLIR needs the [Spinnaker GenTL producer](https://softwareservices.flir.com/Spinnaker/4.4/guides/genicam-gentl.html)
from Teledyne's SDK. Set `CAMREC_GENTL_CTI` to the full path of its `.cti`
file, or make its directory available through `GENICAM_GENTL64_PATH`.
Run `camrec doctor flir` to check discovery. Basler can alternatively use
its own GenTL producer: install `camrec[gentl]`, point `CAMREC_GENTL_CTI`
at a Basler `.cti` file, and use `route = "gentl"` under `[session]` in the
recording profile. The default Basler route is pypylon. Both GenTL routes
still need a real-camera trial.
An external pulse source can drive a qualified camera trigger input without
camrec controlling the source. A DAQ records camrec's electrical outputs with
its own software; camrec does not use a DAQ as the camera clock.

### PiOpsin network cameras

A PiOpsin camera keeps every frame in its own buffer until camrec has it. For
such cameras camrec behaves differently in a few points:

- A silent connection is not a lost camera. The tile says that the camera is
  unreachable and keeps recording, and the frames follow when it is back.
- **Stop**, and the end of a fixed duration, take effect at that moment on the
  camera. The recording is finished when the frames taken before it have
  arrived. **Stop waiting** ends it earlier and counts the missing frames.
- Host times in the metadata are those of the capture, not of the arrival.
- Only a restart of the camera, or half an hour without contact, starts a new
  segment with counted losses.
- `stream_format` chooses how frames travel. `raw` and `lossless` are exact.
  `mjpeg` and `h264` change the image *before* camrec sees it: its comparison of
  the finished video then refers to what arrived. The format is recorded in
  `session.json`.
- With `ttl_start` a line of the camera starts and stops the recording;
  `pre_trigger_s` includes up to ten seconds from before the start.
- The measured network speed is compared with what the settings need, and a
  warning is logged when it is not enough.

## Video integrity and timing

- Frames enter a bounded RAM pool and are written to RAW chunks before
  encoding. The recorder verifies encoded chunks frame by frame before
  deleting their RAW source. A failed check leaves RAW available for recovery.
- FFV1 is the bit-exact option. H.264 and H.265 are checked against the source
  with codec-specific quality limits. Hardware encoders are probed before use;
  real GPU quality and throughput still need a local bench run.
- The recorder stores frame IDs, camera timestamps, host arrival times,
  exposure and gain when supplied by the driver. It counts missing frames and
  separates camera, transport, grab, and disk losses where the evidence allows.
  Unknown causes remain unknown.
- `camrec check` reports COMPLETE, TIMING, and, for qualified sync groups,
  SYNCED. `camrec timing-report` writes a measured frame-rate and timing
  analysis. `camrec recover` resumes unfinished encoding and ignores a live
  recording protected by its lock.
- Per-camera failures are isolated in a multi-camera session. System service
  status records whether keep-awake, shutdown handling, thread priority, and
  memory locking are available or degraded on that operating system.

### Image and video formats

The implemented input formats are Mono8, Mono10, Mono12, Mono16, Mono10p,
Mono12p, Mono12Packed, 8-bit Bayer, RGB8, and BGR8 when exposed by the
camera driver. Packed monochrome formats are unpacked to 16-bit samples in
RAW. FFV1 preserves high-bit-depth samples exactly. H.264/H.265 currently
convert high-bit-depth input to 8-bit video; the conversion is recorded in
verification metadata. Use FFV1 when those original sample values matter.

## Synchronisation and external data

- A SyncLink group can drive trigger pulses and compare logged pulses with
  camera pulse IDs and exposure feedback. A camera-primary group can have
  one camera trigger secondary cameras. The AVR and RP2040 firmware packs are
  included as source; their electrical and long-run behavior needs a bench
  qualification on the intended board and wiring.
- TTL input and illumination-output roles are modeled for group workflows.
  The current serial board route refuses unqualified illumination and barcode
  output; simulated behavior is not a claim that those pins are ready for a
  physical experiment.
- The Controller API can keep one SyncLink clock running while selected cameras
  start and stop independently. A configured start/stop input has an armed
  state that discards pre-start frames. Physical I/O behavior still needs a
  board and camera trial.
- `camrec align` fits a second clock from matching digital barcode events.
  CSV and structured NPY input work without DAQ extras. The optional `daq`
  extra adds Open Ephys Binary, SpikeGLX NI, Intan RHD, and TDMS importers.
  The barcode implementation has been tested against its own simulator, but
  has not been verified against external Allen/Open Ephys or rsync recordings.
- `camrec export-nwb` writes a PyNWB file with an external video reference
  and one timestamp per recorded frame. `--archive` makes a checked H.264
  copy of an H.265 video. The experimenter must supply subject age, sex,
  species, and other scientific metadata before archive submission.

See [DAQ alignment](DAQ_ALIGNMENT.md) and [NWB export](NWB_EXPORT.md) for
inputs, commands, and validation limits.

## Operations and extension points

| Tool | Use |
| --- | --- |
| `camrec self-check` | Check FFmpeg, cameras, memory, disk, and recording services on this computer. |
| `camrec doctor flir` / `doctor basler-gentl` | Check camera producer discovery. `doctor linux` and `doctor macos` give platform setup guidance. |
| `camrec bench` | Measure codec and encoder behavior on footage from the intended setup. |
| `camrec offload` | Copy a verified recording, compare every file's SHA-256 hash, and optionally delete the source after verification. |
| `camrec models` | List, probe, validate, and qualify camera descriptors; a model library window is also in the GUI. |
| Controller API | Configure local-time recording schedules and an error webhook; use the same core recorder from a Python application. |

Profiles are TOML. Recording folders contain video, `session.json`,
`recording_summary.json`, camera configuration, frame and event logs, and a
timing report. A group adds `session_group.json` and sync audit files. These
are ordinary files that downstream analysis can inspect without the GUI.

camrec can be extended with another camera driver, a model descriptor, a DAQ
event importer, or a downstream analysis tool. The driver and descriptor
contracts are intended to keep unsupported hardware from silently receiving
timing or electrical guarantees. See [development](DEVELOPMENT.md) for the
source checkout and tests.

## Installation and present limits

Install the extras for the workflow you use: `camrec[basler,gui]` for the
Basler desktop route, `camrec[flir,gui]` for FLIR GenTL, `camrec[daq]` for
DAQ file importers, and `camrec[nwb]` for NWB export. The FLIR route also
needs the vendor's Spinnaker GenTL producer on the recording computer.

Source installation works from a Git checkout on Windows and Linux; macOS has
passed the hardware-free CI suite but its camera installation remains untested.
Windows and Ubuntu evaluation installers can be built locally. There is no
public binary release: third-party licence evidence, clean-machine installation,
and hardware checks are still pending. On any platform, first
run `camrec self-check`, make a short supervised trial at the intended settings,
then inspect `camrec check` before relying on a recording.

The optional Teensy and ESP32 firmware packs, MJPEG tap viewer, network control
API, BIDS export, and a pre-trigger video ring are not part of 0.1. The
separately installed camera SDK and actual board wiring determine which
hardware features can be used. See [hardware validation](HARDWARE_VALIDATION.md)
for the tests still due.
