# Upgrade plan: Basler IR Recorder v5.4 → v6 (multi-vendor, multi-camera, cross-platform)

> **Naming and version.** "v6" is only this plan's working name for the new recorder. Its software
> version **starts at 0.1** and is bumped **only when the owner asks** (§10.5).

Status: **rev 4 — two-phase roadmap** · 2026-12-02 · supersedes the build-order sections of
[AUDIT_toolkits_compiled.md](audits/AUDIT_toolkits_compiled.md); its feature matrix still stands.

**Rev 4 changes** (owner, 2026-12-02):

- the roadmap is now **two phases**, each one large merged development and one release (§13);
- the version restarts at **0.1** and is bumped only on the owner's request (§10.5);
- recording duration is **free run or any fixed duration up to 24 h** (§7.7);
- the camera-type exclusions are **confirmed** (§5.6).

**Rev 3 changes** (owner decisions, 2026-12-02): Qt approved; licence BSD-3-Clause
([LICENSING.md](LICENSING.md)); placeholder package name `camrec`, repo at `D:\Github_clone\camrec`,
hosted on GitHub; DAQs are recorders of our signals only; one vendor per session but any mix of that
vendor's models; a camera model library (§5.6, [design](design/camera_model_library.md)) replaces
hard-coded model support; FLIR driver check deferred. Licence research also changed how bundled builds
ship ffmpeg and pylon (§10.6).

**How this was produced.** Research and verification were done with primary sources on 2026-12-02:

- toolkit audits of pyMultiVideo, PyVAQ, JARVIS and REVEALS, and a survey of 17 more repos;
- the Basler pylon 26.10 / pypylon 26.10 SDK and the a2A2048-114umBAS documentation;
- the Teledyne FLIR Spinnaker 4.4 / PySpin SDK and the Blackfly S reference;
- PyPI wheel file lists for every native dependency;
- a 114-item inventory of the platform-specific code in `basler_ir_recorder.py`;
- a packaging audit.

Rev 1 was then reviewed by six independent adversarial reviewers (recording integrity, hardware/SDK facts, feasibility, requirement coverage, cross-platform/packaging, standards) and an arbiter. They raised 82 findings: 8 blockers, 45 major, 29 minor. All accepted findings are folded in here; rejected ones and the reasons are in Appendix A.

Conventions used below:

- **[BENCH]** marks a fact that the documentation does not settle. It must be measured on the real hardware before code depends on it; all such items are collected in §16.
- **pw** means person-weeks for one experienced developer, ±30 %.

---

## 0. Summary

**The aim.** Keep every v5.4 guarantee:

- RAW is written first, and every frame is verified before its RAW is deleted;
- every loss is counted, with its cause;
- timing comes from the camera clock;
- recordings recover after a crash or power cut;
- no frame is ever padded.

**What v6 adds:**

- **Any number of cameras**, run **independently** (each with its own start/stop), **hardware-synced**, or **clock-shared but independently started**.
- **Several camera vendors**, through a frontend (vendor driver) → backend (our pipeline) split. Basler is first; FLIR follows. **One vendor per session; any mix of that vendor's models in one session.**
- **A camera model library.** Users add any model by describing (and, with a connected camera, probing) the features that can break the app or that integration needs, so every area-scan Basler and FLIR model on USB3, GigE or CoaXPress can be supported without code changes. The few excluded camera types (line-scan (Basler racer/racer 2), embedded BCON/MIPI/GMSL, Camera Link, and 3D/ToF multi-part (Basler blaze)) are listed with reasons in §5.6 (confirmed by the owner).
- **Pluggable clock / trigger / TTL hardware.** DAQs record our signals with their own software and are never driven by us; pulse generators and behaviour boxes can clock cameras without any communication. Arduino, Teensy, RP2040 and similar boards are added as data-only "sync device packs" that speak one small serial protocol.
- **Platforms.** Windows and Linux are first-class. macOS on Apple Silicon is best-effort, through pip alone, with nothing for us to build or sign.
- **A simpler main window.** Every advanced setting stays reachable and is generated from one schema.
- **Three install routes:** Setup.exe, the portable zip, and `git clone` + `pip install`.

**Plan shape and cost.** Two large merged developments (§13):

- **Phase 1 — Core recorder** (≈ 48–59 pw) delivers the owner's priorities in one release: multi-camera (independent and synced, mixed models of one vendor), a serial Arduino trigger, Linux + Windows, pip from a clone, the Qt GUI, and recording either as a free run (until stopped) or for a fixed duration of up to 24 h.
- **Phase 2 — Extensions and distribution** (≈ 23–30 pw; ≈ 30–37 with optional items) covers everything else.

The total is ≈ 71–89 pw, or ≈ 78–96 pw with optional items.

**Decisions.** Made on 2026-12-02 and recorded in §15. Still open (§15): the final package name; the FLIR route once the deferred `.cti` check is done (it gates the FLIR part of Phase 2 only); the GitHub owner/organisation; hardware; and two conditional items (Python 3.12 baseline, tech-transfer sign-off).

---

## 1. Requirements and where they are met

| # | Requirement (owner) | Where |
|---|---|---|
| R1 | Clock/TTL/sync optional and pluggable: Arduino, Teensy, similar, via simple patches/"DLCs"; DAQs only record our signals (R2) | §6 |
| R2 | A DAQ is a recorder of our signals: we emit hardware signals (exposure-out, gate, barcode) for it to record with its own tool; we never talk to it or use it as a clock | §6.1, §6.9 |
| R3 | Where a missing feature can be built better than existing toolkits, do so | §2 |
| R4 | Simplify GUI **and windows**, keep advanced settings modifiable | §8 |
| R5 | Multi-camera optional; independent (parallel but individual start/stop) **and** synced; warn if the PC looks insufficient, user may proceed | §7 |
| R6 | Multi-vendor via frontend/backend split; data and variables transformed to fit the backend | §5 |
| R7 | Audit Basler + FLIR SDKs and GitHub toolkits; current standards; cover use cases | §3, §11, §12, Appendix B |
| R8 | pip install from a local clone (not PyPI yet) | §10 |
| R9 | Linux + Windows; macOS too if pip works with no building/signing by us | §4, §9 |
| R10 | A window where users add camera models by entering the features that can break the app or are needed for integration, so the entire Basler and FLIR model catalogues can be supported | §5.6 |
| R11 | Different vendors need not share a session; **different models of the same vendor must** | §5.2, §5.6, §7 |

**R1/R2, confirmed by the owner.** A DAQ is a **recorder of our signals**: it records the exposure-out,
recording-gate and barcode lines we emit, with its own software, and its files are the input to
`recorder align`. We never drive or talk to a DAQ, and a DAQ is not used as the frame clock.

The `external` clock mode (§6.2) stays for other pulse sources we do not talk to, such as a function
generator, a behaviour box, pyControl/Bpod, or the lab's own Arduino sketch. It needs no pack.

Sync device packs ("DLCs") are for boards that **we** program and talk to over serial. Without a sync device, TTL inputs are limited to the camera's free I/O lines; see the line budget in §6.8.

---

## 2. Beyond the surveyed toolkits

Among the 4 toolkits audited in depth and the 17 surveyed (evidence: AUDIT files + Appendix B; the per-repo
landscape table is to be committed as `AUDIT_landscape.md`), we found none that does all of the following,
and most do none:

1. **Verify every frame before deleting RAW** (v5.4 already does; no surveyed tool does).
2. **Closed-loop trigger audit, per camera, live.** Four independent counts must agree:
   - pulses the sync device sent;
   - camera `ExposureActive` edges seen back by the sync device;
   - the camera's own trigger counter / `FrameTriggerMissed` events;
   - frames written.

   A mismatch says *where* the loss happened: wire, exposure overlap, USB, or host. The surveyed tools infer loss only from frame-ID gaps.
3. **Independent and synced multi-camera in one tool, with a third mode: clock-shared independent.**
   One camera failing never stops another. The surveyed tools are collective-start only; PyVAQ comes closest, with per-camera *write enable*.
4. **DAQ alignment without talking to the DAQ.** We ship the established **Open Ephys/Allen barcode
   format** plus pyControl-compatible **Rsync**, and `recorder align` has DAQ-file importer plugins.
5. **A capacity planner that names the bottleneck.** It covers USB controller, disk, encoder, **verification**, RAM, GPU sessions and CPU, and reports how many cameras this PC can sustain.
6. **Plugin system** for camera drivers, sync devices and DAQ importers, through Python entry points.
7. **`recorder check`**: CI-style verdicts (COMPLETE / SYNCED / TIMING) that exit non-zero, for single and cross-camera recordings, on any copy of the folder.
8. **NWB export with an explicit timebase.** It provides per-frame timestamps, a frame-metadata table, and a codec check against nwbinspector.
9. **Hardware-free test doubles** (a `fakepylon` double, the `fake` driver, and `PYLON_CAMEMU`), with injected drift, drops, disconnects, missed triggers, slow disks, SIGTERM and crashes, so every guarantee is regression-tested.

**Borrowed, with credit:**

- syncrec: encoder probe with N parallel sessions; dummy backend.
- campy and dattalab: recorder-driven trigger MCU.
- dattalab: TTL edges logged on the MCU clock.
- strawlab triggerbox: host↔device clock model.
- pyMultiVideo: pause pulses while cameras arm; Subject ID required.
- PyVAQ: per-camera state machines keyed by serial; GPU session cap.
- ataraxis: GenICam config snapshot per recording.
- IBL and Akam: per-frame line-status column.
- Allen/Open Ephys: barcodes.
- pyControl: Rsync.

**Not copied:**

- syncrec's placeholder frames, which would violate "never padded";
- PTP/action commands (GigE only; our cameras are USB; the abstraction leaves room for them);
- online JPEG (JARVIS);
- host-clock timestamps and hard-coded fps (REVEALS);
- NI-DAQ as the only clock (PyVAQ);
- montage output.

---

## 3. SDK facts that shape the design

### 3.1 Basler (pylon 26.10, pypylon 26.10)

**pypylon.**

- Wheels are `cp39-abi3` for win_amd64, manylinux_2_31 x86_64/aarch64, and macOS 14 arm64/x86_64, so one wheel per OS covers Python 3.9–3.15.
- Each wheel bundles the pylon runtime, the USB/GigE/GenTL transport layers, the camera emulator, and (on macOS) the `.cti` producers. Licence: the binding code is BSD-3, but **the wheel as installed carries the proprietary pylon runtime under the Basler EULA**, which allows pylon only to operate Basler hardware ([LICENSING.md](LICENSING.md)).
- What pip alone does not provide:
  - **Windows:** Basler's signed USB3 Vision driver (pylon installer or `pylon_USB_Camera_Driver.msi`; admin, once).
  - **Linux:** udev rules (root, once), and `usbcore.usbfs_memory_mb` raised from the 16 MB default.
  - **macOS:** nothing. USB is user-space libusb, and the framework is Basler-signed.
- **pypylon ≥ 26.6 changed behaviour, and we already pin 26.8.** A missing node returns a `PlaceholderParameter` instead of raising. Every `node(...) is None` feature test in v5.4 must become `IsAvailable()` / `IsReadable()` / `IsWritable()` (Phase 1).

**a2A2048-114umBAS (ace 2 R Basic) I/O.**

| Line | Type | Input spec | Output spec |
|---|---|---|---|
| Line1 | opto input only | > 5 mA; logic 1 > 2.2 V; input delay ≈ 4.5–7.5 µs rising, 19–28 µs falling | – |
| Line2, Line3 | GPIO | logic 0 < 0.8 V, logic 1 > 2.0 V, < 1 µs delay | open collector, ≈ 650 Ω internal pull-up, **3.3–24 V** (below 3.3 V "unreliable"), ≤ 50 mA |

There is **no opto output and no Line4**.

**Trigger and events.**

- `TriggerSelector` FrameStart/…
- `TriggerSource`: Line1–3, Counter, Timer, Software, SoftwareSignal1–3.
- `TriggerActivation`: RisingEdge, FallingEdge, AnyEdge, LevelHigh, LevelLow.
- **Overlap is always on.** A trigger that arrives while the camera is not ready is **silently ignored** and raises the `FrameTriggerMissed` event.
- Other events: `FrameBufferOverrun`, `Overrun` (event loss), `ExposureEnd`, `FrameStart`.
- `FrameTriggerWait` is a **line source**, not an event.

**Chunks, counters, timers and stats.**

- Chunks: Timestamp (1 ns ticks), FrameID, ExposureTime, Gain, PayloadCRC16, LineStatusAll, CounterValue.
- **Basler's pages contradict each other on CounterValue for this model**, and it is undocumented whether a Counter counts *ignored* trigger edges [BENCH].
- Counters 1–2 (stop at `CounterDuration`; no wrap). Timers 1–2.
- No PTP and no action commands on USB.
- Host stream stats: `Statistic_Failed_Buffer_Count`, `Statistic_Missed_Frame_Count`, `Statistic_Resynchronization_Count`.

**Multi-camera API.** `InstantCameraArray` funnels every camera through one `RetrieveResult`, so **we do not use it**: we use one grab thread per camera.

**USB bandwidth.**

- Planning constant: ≈ 380 MB/s usable per USB3 Gen1 host controller (10⁶ units). Basler AW001260 measured ~450 MiB/s total with 4 cameras on a good Intel xHCI.
- One full-sensor Mono8 stream at 30 fps is ≈ 96 MB/s. At its 114 fps maximum it is ≈ 359 MB/s, which is a whole controller.
- pylon 26.10 restriction: disable Intel USB link power management.

### 3.2 Teledyne FLIR (Spinnaker 4.4)

**PySpin cannot be a pip dependency.**

- The wheel sits behind a Teledyne login.
- It must match the installed SDK build exactly.
- It exists only for **Python 3.10 and 3.12**: Windows, macOS 14+ arm64, Ubuntu 22.04 → 3.10, Ubuntu 24.04 → 3.12.
- Its 3.10 wheel needs NumPy < 2.
- The PyPI `spinnaker-python` package (2.4, cp38, 2021) is useless. simple_pyspin, EasyPySpin and rotpy are abandoned.

**Pip-friendly route: `harvesters` + `genicam` 1.6.0.**

- Wheels cover cp310–cp314 on win_amd64, manylinux2014 x86_64/aarch64 and macOS arm64.
- They drive the vendor's GenTL producer (`.cti`).
- On Windows the Spinnaker `.cti` path is confirmed. **On Linux and macOS it is unconfirmed.** That is a precondition for the FLIR route decision (§15, still-open item 3).

**Blackfly S (BFS-U3) I/O and node differences.**

- Line map:
  - **Line0:** opto input, 3.5–7 mA.
  - **Line1:** opto output, open collector.
  - **Line2:** GPIO, open-drain; its pin also carries the camera's 3.3 V VOUT.
  - **Line3:** non-isolated input, **2.6–3.6 V max, never driven from a 5 V Arduino**; shares a pin with VAUX.
- Chunks: `ExposureEndLineStatusAll`; **no counter chunk**.
- The timestamp tick is read from `TimestampIncrement`.
- Loss counters: `StreamDroppedFrameCount`, `StreamLostFrameCount`, `StreamIncompleteFrameCount`.
- Buffering: `StreamBufferHandlingMode=OldestFirst` with a manual buffer count.

**Redistribution.** The terms are not published, so we chain the official silent installer and never copy its DLLs.

### 3.3 Consequences

**Vocabulary and capabilities.**

- The **backend vocabulary is GenICam SFNC feature names, PFNC pixel-format names and SI units.** Exact versions are pinned in Phase 1 and recorded per recording.
- Lines are addressed by **role**, never by number.
- Every audit is **capability-driven** and states in the summary which audits ran.

**Python versions.**

- Portable builds use **Python 3.12**: the only version that PySpin and pypylon both support on Windows, macOS and Ubuntu 24.04.
- pip installs accept 3.10–3.14.
- Python 3.10 reached end of life in October 2026, so it is kept **only** for the PySpin-on-Ubuntu-22.04 case and tested with its own lock file (§10.5).

---

## 4. Platform support matrix

| | Windows 10/11 x64 | Linux x86_64 (Ubuntu 22.04/24.04) | Linux aarch64 | macOS 14+ arm64 | macOS x86_64 |
|---|---|---|---|---|---|
| Tier | **1** | **1** | 2 | **2: best-effort, pip only** | 3: unsupported, may work |
| Install routes | Setup.exe, portable zip, pip | pip; portable uv tarball (Phase 2) | pip | pip | pip |
| Basler | pip + Basler USB driver | pip + udev + usbfs | same | pip only [BENCH: never run] | pip, untested |
| FLIR (PySpin) | manual wheel, Py 3.10/3.12 | manual; 22.04→3.10, 24.04→3.12 | manual | manual, 3.10/3.12 | ✘ |
| GenTL (harvesters) | ✔ | ✔ if `.cti` present (unconfirmed) | ✔ same | ✔ same | ✘ (no genicam wheel) |
| ffmpeg | pip: imageio-ffmpeg (gyan 9.0.2 after pin bump); Setup.exe/zip: downloaded at first run, or BtbN + sources (§10.6) | imageio-ffmpeg (BtbN static) or distro | same | **Homebrew ffmpeg recommended** | imageio-ffmpeg (evermeet) |
| GPU encode | NVENC, QSV, AMF | NVENC, **VAAPI**, QSV | NVENC | VideoToolbox (`-q:v` on Apple Silicon) | VideoToolbox bitrate-only |
| Keep awake | ExecutionState + PowerRequest | logind block inhibitor (**lid close still suspends** unless `HandleLidSwitch` is configured; self-check warns) | same | IOPM assertion / `caffeinate -i -w` | same |
| Shutdown / logout | WM_QUERYENDSESSION hold | block inhibitor if polkit allows (local session), else delay (≤ 5 s) + counted loss (§9.3) | same | quit handler only; cannot hold | same |
| Durable flush | `FlushFileBuffers` (fsync) | fsync + directory fsync | same | **`F_FULLFSYNC`** | same |
| GUI | ✔ | Tk: python3-tk or bundled; Qt: needs `libxcb-cursor0` | Qt: manylinux_2_39 → not Ubuntu 22.04 arm64 | Qt (PySide6 wheels); interim Tk UI: Tk 9 moving target in python.org 3.14 | – |
| Tested by us | ✔ | dual-boot Ubuntu on the lab laptop (min.), then a dedicated PC | optional | **no Mac available** | no |

**Why macOS qualifies under R9.**

- Nothing has to be compiled.
- pip sets no quarantine flag, so Gatekeeper and notarisation do not apply to our `.py` files run by a signed Python.

**Caveats, stated in the README:**

1. Apple Silicon kills a native binary that lacks a valid (even ad-hoc) signature. The self-check detects a SIGKILL of the bundled ffmpeg and prints the user-side fix (`codesign --force -s - <path>`, no Apple ID needed), or tells the user to install Homebrew ffmpeg.
2. macOS cannot hold a shutdown, and lid-close sleep can only be delayed.
3. Durable writes use `F_FULLFSYNC`.

macOS stays best-effort **until someone runs `recorder self-check` and an 8-hour soak on a Mac**.

---

## 5. Architecture: frontend/backend split (R6)

### 5.1 Layers

```
 ┌──────────── UI (Record / Setup / Advanced / Diagnostics) ─────────────┐   CLI (headless)
 └──────────────────────────────┬────────────────────────────────────────┘        │
                                │ Controller API (commands, settings, snapshots, events)
 ┌──────────────────────────────▼──────────────────────────────────────────────────▼─┐
 │ Controller: N × CameraSession · SyncService · ResourceBudget · Preflight · Recovery│
 └───────┬─────────────────────────────────────────────┬──────────────────────────────┘
         │ Frame + FrameMeta + DriverEvent             │ SyncEvent (seq, type, n, t_us, pins)
 ┌───────▼──── Camera frontends ───────┐      ┌────────▼──────── Sync frontends ────────┐
 │ basler · genicam · flir(opt) · fake │      │ synclink-serial · external · cam-primary│
 │ + entry point "recorder.cameras"    │      │ + entry point "recorder.sync"           │
 └─────────────────────────────────────┘      └──────────────────────────────────────────┘
 ┌────────────────────────── Backend core (vendor-free) ───────────────────────────────┐
 │ FramePool → RawChunkWriter → EncodeService (shared, per-recording bound) → Verify →  │
 │ Join → Timing/Check → Export (NWB) · Frame taps · Platform services (Win/Linux/macOS)│
 └──────────────────────────────────────────────────────────────────────────────────────┘
```

The **Controller** is a real extraction, **Phase 1**. Today `App` builds the encoder and the worker, owns the recovery scan, and hands Tk dialog callbacks to the encoder; it reaches into the worker in 55 places. After the extraction, the Tk/Qt UI and `recorder record` are both clients of the Controller.

### 5.2 Driver contract

```python
class CameraHandle(Protocol):
    info: DeviceInfo                 # vendor, model, serial, interface, user_id, fw, sdk/producer versions, SFNC version
    caps: Capabilities               # read from the device via IsAvailable/IsReadable/IsWritable, never by node existence
    def apply(self, s: ImageSettings) -> Applied          # exposure_us, gain_db, fps, binning, roi, pixel_format — READ BACK
    def lock_fixed(self) -> list[str]                      # auto exposure/gain/white balance, LUT, gamma off; returns violations
    def configure_io(self, io: IoConfig) -> Applied        # role → line, trigger, outputs, counters, events
    def enable_metadata(self, want: set[MetaField]) -> set[MetaField]
    def start(self, buffers_bytes: int) -> None
    def retrieve(self, timeout_s: float) -> Frame | Timeout | GrabFailed
    def stats(self) -> TransportStats                      # normalised loss/link counters
    def stop(self) -> None
    def reopen(self) -> Applied                            # used by reconnect; increments segment
    def snapshot_config(self, path: Path) -> None          # .pfs / UserSet dump kept with every recording
    def raw_node(self, name: str) -> RawNode | None        # Advanced node browser / escape hatch
    def on_removed(self, cb: Callable[[], None]) -> None
```

- **Buffer ownership.** `Frame.pixels` is valid **only until `frame.release()`**. The backend copies the frame into its FramePool slot and releases it inside the acquisition thread, before the next `retrieve()`. No SDK buffer outlives one loop iteration.
- **`FrameMeta`.**
  - Fields: frame_id, camera_ts_ticks, tick_hz, exposure_us, gain_db, line_status bits, trigger_counter, crc_ok, roi offsets, **PFNC pixel format + significant_bits**.
  - **`segment` + `tick_reset`:** the driver increments `segment` on every (re)open.
  - **`host_ns_at_retrieve`:** taken by the backend immediately after `retrieve()` returns.
  - Every field the device cannot supply is **`None`**. The backend never invents a value.
- **Device ownership.** A session has **one vendor** (§5.6). Cameras of any other vendor are listed greyed out ("different vendor — start a new session"). Within that vendor, each camera uses the route its descriptor needs (pylon, PySpin or GenTL), so any mix of the vendor's models can share a session (R11). Each serial is owned by exactly one CameraHandle on one route, and a GenTL producer is opened only for the serials assigned to it. The genicam driver never routes non-Basler cameras through pylon or Basler's producers (EULA).
- **No module-global model facts.** Every camera resolves its own model descriptor (§5.6); sensor size, binning choices, chunk names, tick rate and node names come from it, not from constants.
- **Driver conformance suite** (runs against basler, fake and genicam). It checks:
  - release timing;
  - segment increments on reopen;
  - that unsupported fields are `None`;
  - capability detection with `PlaceholderParameter` nodes;
  - read-back of applied settings.

### 5.3 Pixel formats (the Phase 2 pixel-format work; Mono8-only until then)

- **Accepted formats:** PFNC Mono8, Mono10, Mono12 and Mono16 (unpacked, in a 16-bit container), Bayer\*8, and RGB8/BGR8. Packed variants (Mono10p, Mono12p, Mono12Packed) are unpacked by the frontend, which keeps the PFNC name and `significant_bits`.
- **Encoding input.** Each format declares its ffmpeg input `pix_fmt` (gray / gray10le / gray12le / gray16le). Bayer is stored as a grey plane plus a `cfa_pattern` unless FFV1 Bayer input is verified.
- **Verification.**
  - The verifier decodes to the same `pix_fmt`.
  - The PSNR peak is 2^significant_bits − 1.
  - Bias and max-abs are measured in LSBs of the stored depth.
  - There is no silent 12→10-bit truncation. If chosen, it is logged together with its expected bias.
  - Debayer-before-encode is verified against the same debayer of the acquired frame.
  - RGB is checked with PSNR per channel.
  - **The MD5 is always taken of the frame as acquired.**
- **Colour cameras.** `lock_fixed` also disables BalanceWhiteAuto and colour-transform auto, and logs the white-balance ratios.
- **Until the Phase 2 pixel-format work ships**, Capabilities filtering limits drivers to Mono8.

### 5.4 Drivers

| Driver | Phase | Notes |
|---|---|---|
| `fakepylon` (test double, not a driver) | 1 (first, Foundations) | implements only the pypylon surface v5.4 uses; injected via `sys.modules` |
| `basler` | 1 | extraction of today's pylon code, behaviour-preserving; the hard `CAMERA_MODEL` filter is replaced by descriptor matching (§5.6) |
| `fake` | 1 | CameraDriver simulation: patterns, drift, drops, reconnects, missed triggers, slow delivery |
| `genicam` | 2 | harvesters + any `.cti`; first exit test is the owner's Basler via Basler's GenTL producer [BENCH: is the `.cti` in the wheel?] |
| `flir` | 2, optional | native PySpin for features GenTL cannot reach; manual install, `recorder doctor flir` |

### 5.5 Threads, processes, frame taps

- **Threads.** One acquisition thread per camera, one writer thread per camera, and **one shared EncodeService** (§7.2). The GIL is not a bottleneck at our rates: acquisition, MD5 and the write cost ≈ 1 % CPU per Half-res camera, and hashlib, numpy copies and file I/O release the GIL. CameraSession is the boundary at which a camera could move into its own process if profiling ever demands it.
- **Frame tap.** A bounded, drop-oldest, decimated (configurable fps), read-only queue per camera, exposed through the entry point `recorder.taps`.
  - A tap can never block acquisition or writing.
  - Tap drops are counted separately from recording loss.
  - Closed-loop latency is not guaranteed; Bonsai or DLC-live read the tap.
  - The interface is defined in Phase 1; a localhost MJPEG viewer is optional (Phase 2).

### 5.6 Camera model library (R10, R11)

Full design: [design/camera_model_library.md](design/camera_model_library.md) (descriptor schema
`camdesc/1`, field catalogue, worked examples for the a2A2048-114umBAS and a FLIR BFS-U3-16S2M).

**Why.** v5.4 supports exactly one model through constants (`CAMERA_MODEL`, sensor size, binning choices,
chunk names, the 1 GHz tick). v6 replaces them with a **model descriptor** per camera model, so any model
of either vendor can be supported by adding data, not code.

**Three layers.**

1. **Model descriptor** (TOML, one per model; optional per-serial *unit overlays*): facts about the model —
   identity and matching, sensor/ROI/binning, pixel formats and bit depth, timing and chunks, node names
   mapped to the SFNC vocabulary, autos to switch off, I/O lines with **electrical specs and allowed
   roles**, trigger/counter/event behaviour, transport and buffers, verification hints.
2. **Dialect presets** that descriptors inherit, holding a family's node-name dialect: `basler.ace2`,
   `basler.classic_usb`, `basler.classic_gige`, `flir.sfnc2`, `flir.pgr_legacy`, `generic.sfnc2`.
   With these, recording a known family needs **no manual fields**.
3. **Driver-route profiles** (code): facts about pylon / PySpin / GenTL rather than about a camera.

**Probe, don't type.** Most fields are read from a connected camera:

- a read-only tier that runs automatically;
- an active tier (write and read back, short test grab). It needs consent, runs only on idle cameras,
  and restores a snapshot afterwards.

What the probe cannot know is entered by hand with a source reference: electrical limits, line types,
timestamp latch point, gain formula. **Electrical values are never probed or guessed;** a line without
them cannot take a role.

**Qualification levels**, kept separately for the `record` and `sync` scopes and stamped with firmware and
route:

| Level | Meaning | Allows |
|---|---|---|
| L0 draft | saved, may be invalid | editing |
| L1 declared | schema-valid, required fields filled | matching, preview |
| L2 probed | probe agrees with the declaration (or conflicts resolved) | recording, with a "not yet qualified" banner |
| L3 qualified | record battery R1–R8 passed (read-back, autos off, 120 s loss-free run, encode/verify round trip per pixel format the driver accepts (Mono8 until the Phase 2 pixel-format work), tick vs host clock, stop/start/reopen, unplug, host stall); sync battery S1–S3 for `trigger_in`/`exposure_out` roles, S4–S6 for `ttl_in` roles and the exact closed-loop audit | recording without banner; synced groups, line roles |
| L4 field-tested | ≥ 3 recordings, ≥ 8 h, clean `check` reports | badge only |

Editing a field, a firmware outside the qualified stamp, or a matching known issue demotes the level.

**Runtime invariants never trust the descriptor.** Every session checks, whatever the descriptor says:

- tick rate against the host clock over the first 10 s;
- read-back of every applied setting;
- frame-ID contiguity;
- chunk presence on the first frame.

**Conflict rules.**

- *Probeable facts:* the camera wins for that session, and the descriptor is never silently rewritten.
- *Manual-only facts:* the declaration wins until a measurement contradicts it; then the dependent scope
  is blocked.

**Matching.** Descriptors match on vendor + exact model or glob + firmware range + interface, by a
deterministic specificity order (user > lab share > built-in at equal specificity). An exact tie is an
error, never a silent pick. Family globs are capped at L2.

**Unknown models.**

- An unknown model of the session's vendor can preview and record **free-run, independently**, as
  "provisional", after the automatic probe.
- It cannot join synced groups or take line roles.
- A banner offers "Add this model…", which opens the library window with the probe loaded.
- **What still blocks a model** (known or unknown), always shown with the reason:
  - line-scan (Basler racer, racer 2): the pipeline, verification and timing work per area frame; line assembly is a different product. **Permanent exclusion** (confirmed by the owner, 2026-12-02).
  - embedded interfaces (BCON/MIPI dart, GMSL) and Camera Link: no PC-side timestamps, chunks or events through the SDK, or a frame grabber is needed. **Permanent exclusion** (confirmed).
  - 3D/ToF multi-part output (Basler blaze): needs GenDC/multi-part, out of scope (§13.4). **Permanent exclusion** (confirmed).
  - no Mono8 format: **temporary**, lifted by the Phase 2 pixel-format work.
  - exposure not writable, or an auto feature that cannot be switched off: the v5.4 guarantee of fixed, read-back brightness would break.
  - no installed route can open the camera (e.g. a FLIR model before PySpin or a `.cti` is installed): fixed by installing the SDK.

**Same-vendor, mixed-model sessions** (R11). One vendor per session; each camera uses the route its descriptor needs (§5.2). Every camera resolves its own descriptor. The Setup wizard
shows a **compatibility matrix** (cameras × checks):

- descriptor level per camera;
- per-camera pixel format and encoder budget;
- per-camera tick rate and latch point;
- input-delay skew on a shared trigger net, e.g. ace 2 opto 19–28 µs falling vs GPIO < 1 µs;
- the group's maximum triggered rate (slowest member);
- trigger activation support;
- loss-audit strength (the weakest member sets the group label);
- electrical compatibility of a shared trigger net — driver voltage between every input's
  `v_high_min` and the lowest `v_abs_max`, and total opto current;
- exposure-out pull-up ranges;
- bandwidth per USB controller or NIC, with USB and GigE planned separately;
- firmware known issues.

Red cells block the affected group or role. Amber cells warn and are logged.

**The window** ("Camera model library", Qt):

- **Layout:** a library tree (vendor → family → model, each with level badges), a field editor, and an
  issues/qualification panel.
- **"Use" boxes** (Record / Trigger-sync / TTL-outputs) decide which fields are required. The default
  filter **"Needs attention"** shows only required fields that are missing, conflicting or unverified.
  Complete sections collapse to one green line.
- **Guided steps:**
  1. pick a source (connected camera of the session vendor, datasheet, or "start from similar");
  2. probe;
  3. review the auto-filled fields (only surprises are expanded);
  4. fill the manual fields for the ticked uses, with electrical templates such as "ace 2 GPIO" or
     "BFS Line3, 3.6 V max", each needing a datasheet reference;
  5. validate (live lint);
  6. qualify (R/S tests with generated wiring diagrams);
  7. save.
- **Also:** import/export `.camdesc.zip` with evidence and SHA-256 manifest; imported sync scope is capped
  at L2 until local S-tests pass; "Why this descriptor?" explains matching.
- **Headless equivalent:** `recorder models list|probe|validate|qualify|export|import`.

**Storage.**

- Built-in descriptors ship in the package (`resources/camera_models/`); built-in L3+ descriptors carry
  evidence.
- The user library lives in the platformdirs data folder. An optional read-only lab share path lets a lab
  share descriptors.
- New built-ins arrive by pull request. CI validates the schema, lints, and replays the stored probe dump
  through the driver conformance suite.
- Every recording stores the resolved descriptor, its revision, content hash and level.

**Phasing** (§13).

- **Phase 1:**
  - schema, loader, dialect presets and matching;
  - probe (both tiers) and record tests R1–R8;
  - the `recorder models` CLI;
  - the built-in a2A2048-114umBAS descriptor;
  - the Qt window, the unknown-model flow and the compatibility matrix;
  - sync tests S1–S3, which give L3 sync scope for `trigger_in` and `exposure_out`, so synced groups ship
    in Phase 1.
- **Phase 2:**
  - sync tests S4–S6 (TTL latch, counter limit, timestamp latch point), needed for `ttl_in` roles and the
    exact closed-loop audit;
  - FLIR dialects and descriptors.

---

## 6. Sync, clock and TTL layer (R1, R2, R3)

### 6.1 Roles, not boards

**Clock modes.** Each camera gets one clock mode per recording:

| Clock mode | Frame times set by | Hardware |
|---|---|---|
| `free-run` (default, v5.4) | camera's own oscillator | none |
| `sync-device` | our sync device pulses the trigger input | Arduino, Teensy, RP2040, … |
| `external` | something we **don't talk to** pulses the trigger input | function generator, behaviour box, pyControl/Bpod, a lab sketch (a DAQ is a recorder of our signals, not a clock: §1) |
| `camera-primary` | camera A's exposure output triggers cameras B…N | wires + external pull-up supply (§6.8) |

**Signal roles.** Any number of these are optional:

| Role | Direction | Recorded where |
|---|---|---|
| `trigger_in` | clock → camera | camera FrameID/counter |
| `exposure_out` (`ExposureActive`) | camera → DAQ / sync device | DAQ file; `sync_events` (F lines) |
| `ttl_in` (camera-latched, `LineStatusAll`) | rig → camera line | per-frame CSV column |
| `ttl_in` (device-latched, µs) | rig → MCU | `sync_events` (E lines) |
| `gate_out` (recording active) | sync device → DAQ | DAQ file |
| `barcode_out` | sync device (or camera UserOutput) → DAQ | DAQ file + `sync_events` (B lines) |
| `illum_out` | sync device → LED driver, gated to each pulse with lead and width ≤ exposure; optional A/B pattern logged per frame as `illum_state` | per-frame CSV |
| `start_stop_in` | rig → MCU or camera line; level-gated or edge-toggled | `events.jsonl` |

**Remote start/stop by TTL** (`start_stop_in`) needs an **armed** state:

- Frames are acquired but not recorded while armed.
- Armed frames are counted as `armed_discarded`, never as loss.
- Example: a pyControl or Bpod task starts and stops one recording per trial.

### 6.2 External clock (no communication)

- **Setup.** The camera runs with `TriggerMode=On` on its `trigger_in` line, and the user types the nominal rate.
- **Pre-flight.** It waits for N frames. If none arrive it reports *"no trigger on Line1 — check the pulse source is running"* and offers **"start anyway, wait for trigger"**.
- **What a synced group on an external clock can and cannot do:**
  - We cannot pause a source we do not control, and software counter resets on N cameras are not simultaneous.
  - So such a group gets a shared `pulse_index` **only** if the counters are reset while the source is stopped (operator prompt), or by a shared hardware reset line.
  - Otherwise each camera is aligned through its own pulse counter and the camera clock, and `check` reports SYNCED as "not established".

### 6.3 Sync device packs (the "DLC" model)

**Folder packs are data only. The recorder never imports Python from a folder path.**

```
synclink-avr/
    manifest.toml     # name, boards, fw version, protocol_major, firmware_sha256 per binary,
                      # pins → roles, caps: max_pulse_hz, hw_capture_inputs, isr_inputs, edge_res_us,
                      # link_bytes_per_s, max_feedback_cameras, max_sink_ma, achievable rates
    firmware/         # source (Arduino / PlatformIO / Pico SDK) + prebuilt .hex/.uf2
    README.md         # wiring diagram with photos, flashing steps
```

- **Python adapters** for devices that do not speak SyncLink must be **pip-installed packages** that register the `recorder.sync` entry point.
- **Flashing.** `recorder flash`, or the documented steps, verifies `firmware_sha256` first.
- **Version checks.** The host refuses a `protocol_major` mismatch. A firmware version that differs from the manifest only produces a warning, logged in `session.json`.

**Reference packs, in shipping order:**

| Pack | Board | Honest caps | Flashing |
|---|---|---|---|
| `synclink-avr` (**first** — owner's board) | Arduino Uno/Nano/Mega | **Uno R3's MCU runs from a ceramic resonator (±0.3–0.5 %)**, which is common-mode across cameras and harmless for sync but not for absolute rate. Pulses come from Timer1 (prescaler 64 → 4 µs ticks; rate quantised; the programmed period is logged). There is **one** hardware capture input (ICP1/D8), used for camera 0's exposure feedback; the other inputs are ISR-timestamped (edge_res_us ≈ 4–8). Limit ≤ 200 Hz. The 115200-baud bridge carries ~11 kB/s. | arduino-cli / avrdude |
| `synclink-rp2040` (**precision reference**) | Pico / Pico 2 / Tiny2040 | crystal; PIO pulse generation; capture via one PIO SM sampling all input pins with DMA'd 64-bit timer stamps [BENCH: resolution, SM budget]; required for µs closed-loop on > 1 camera | drag-and-drop `.uf2`, no tools |
| `synclink-teensy4` | Teensy 4.0/4.1 | hardware timers, many capture-capable pins | Teensy Loader |
| `synclink-esp32` (optional) | ESP32-S3 | | esptool |

Each further board pack costs ≈ 1.5 pw.

**Board advice.** A sync device is about **one oscillator for everything**, not a more accurate one: its error is common to every camera and to the rig, so it cancels. A crystal matters only when the absolute rate matters, for example when comparing against wall-clock behaviour across hours.

### 6.4 SyncLink protocol v1 (normative)

**Line format.**

- Every line in both directions is `<seq> <TYPE> <fields…> *<crc8>\n`, in ASCII.
- The receiver detects a gap in `seq`.
- `HELLO` returns protocol `major.minor`, `tick_hz`, `counter_bits`, caps and the board uid.

**Device time.**

- Device time is a **64-bit µs count from ARM that never wraps**. Firmware extends 32-bit hardware timers itself.
- The host rejects a non-monotonic `t`.

**Commands and the stream.**

| Direction | Message | Meaning |
|---|---|---|
| host → device | `CFG OUT k role=… rate_mhz=… width_us=…` | configure output k |
| host → device | `CFG IN k role=… edge=…` | configure input k |
| host → device | `CFG BARCODE …` | barcode output parameters |
| host → device | `ARM` | outputs low, counters zeroed |
| host → device | `RUN` | start the pulse train |
| host → device | `STOP` | end it; device reports totals |
| host → device | `STATUS` | query state |
| host → device | `REPLAY <from_seq>` | resend buffered lines |
| device → host | `P n t` | pulse n at device time t |
| device → host | `F cam n t` | exposure feedback from camera `cam` |
| device → host | `E name level t` | TTL edge |
| device → host | `B value t` | barcode emitted |
| device → host | `PB first_n count dt_us` | batched pulses; used above the device's max line rate, with F lines sent only on mismatch |

**Link capacity.** The host warns above 70 % of `link_bytes_per_s`.

**Host loss.**

- While running, the device keeps pulsing and counting.
- It buffers at least the last 60 s of lines.
- After the host reconnects it sends `STATUS` and `REPLAY <from_seq>`. Unrecoverable ranges are logged as `sync_log_gap`; counts stay exact from the device totals.
- An optional watchdog (`watchdog_s`, off by default) stops pulsing after host silence and reports `watchdog_stop`.

**Port opening and resets.**

- Opening a port toggles DTR, which **resets** Uno-class boards; their pins float for 1–2 s.
- Therefore the port is opened, `HELLO` and `CFG` complete, and outputs are driven low **before** any camera gets `TriggerMode=On`.
- DTR/RTS are deasserted where the OS allows.
- Every trigger output has a **10 kΩ pull-down** (§6.8).
- If a second `HELLO` arrives mid-run, the device has reset. That is `SYNC_DEVICE_RESET`, and it ends the synced segment.

**Records kept.**

- Every line is written to `sync_events.csv` via **AppendFile**: fsync every `FSYNC_INTERVAL_S`, torn-line rollback.
- `session.json` stores the **programmed** period, not the requested one.

**Relation to existing protocols.**

- **Firmata** is rejected: it has no hardware-timestamped capture.
- **Bpod and pyControl** are not host protocols for us; their session files are DAQ importers (§6.9).
- **Harp** (open, with an RP2040 core) is the natural interoperability target after v6. Logging an existing Harp clock as a signal source, or a `harp` build of the RP2040 pack, is recorded as future work.

### 6.5 Frame index and loss accounting in triggered modes

v5.4 derives loss, `measured_fps` and CFR **only from FrameID** (`analyse_frame_timing` L2528-2614), and the join retimes to `measured_fps` (L3494-3519). In triggered modes a missed or paused trigger does not advance FrameID. Without the changes below, those losses would go uncounted and the video would be mistimed.

**Authoritative frame index = `pulse_index`.** Sources, in order of preference:

1. the sync device's exposure-feedback (F) log, when a sync device is used;
2. the camera's Counter/`CounterValue` chunk, **only after [BENCH] proves** it exists on the model and counts ignored edges;
3. none. The summary then says *"trigger losses NOT countable"* and `check COMPLETE` exits non-zero.

**`analyse_timing` changes:**

- `frames_missing` = pulse_index gaps + FrameID gaps, each with a cause: `missed_trigger` / `transport` / `host`.
- `measured_fps` is computed from pulse_index steps over the camera-clock span, and **only when the train is periodic** (inter-pulse CV below a threshold).
- When the train is gated or aperiodic: `cfr_ok = False`, `timestamps_v2` is written, and the join **skips** retiming.
- `FrameTriggerMissed`, `FrameBufferOverrun` and `Overrun` events are counted. An `Overrun` (lost events) makes the miss count a lower bound, and the summary says so.

**Reconnects.**

- Every reconnect starts a new segment with a fresh anchor.
- A counter is never assumed to continue across a reopen.
- The pulse offset is re-matched from the device log.

**Audits per mode:**

| Audit | free-run | external | sync-device | camera-primary |
|---|---|---|---|---|
| FrameID gaps + camera/host drop counters (v5.4) | ✔ | ✔ | ✔ | ✔ |
| `FrameTriggerMissed` / overrun events | – | ✔ | ✔ | ✔ |
| Camera counter vs FrameID [BENCH] | – | ✔ | ✔ | ✔ secondaries |
| Pulses sent vs frames written | – | – | ✔ | – |
| Exposure feedback vs pulses sent (live, per camera) | – | – | ✔ | – |

The summary lists which audits ran and why the others did not.

### 6.6 Start/stop handshake (synced group, sync-device or camera-primary)

**Before arming,** force on every camera in the group:

- `ExposureMode=Timed`, `TriggerSelector=FrameStart`, `TriggerActivation=RisingEdge`.

**Refuse to start when:**

- the rate exceeds `ResultingFrameRate − 2 %`;
- exposure + readout does not fit in the pulse period.

**Start sequence:**

```
port opened + HELLO/CFG + outputs low
  → configure all cameras (TriggerMode=On) → CounterReset on every camera, read back 0
  → StartGrabbing all → all READY → device ARM → RUN
  → first frame of every camera must carry the expected counter, else abort
STOP: device STOP → wait last in-flight frame per camera → stop grabbing → collect device totals
```

In camera-primary mode, the secondaries are armed first and the primary is started last.

**Mixed opto and GPIO triggering.** If a group mixes opto-triggered and GPIO-triggered cameras, the ≈ 5 µs offset between the line types is recorded per camera.

### 6.7 Clock-shared independent mode (R5 "parallel but individual" with a common clock)

- The device is ARMed **once per session** and runs from session open to session close.
- Each camera starts and stops on its own, and resets its own counter at its own start.
- `pulse_offset` is matched from the first F line to that camera's first frame, so `pulse_index` stays globally comparable.

### 6.8 Electrical guidance and the line budget (enforced by the Setup wizard)

**Line budget for the a2A2048-114umBAS:**

| Profile | Line1 (opto in) | Line2 (GPIO) | Line3 (GPIO) | Free for TTL/barcode |
|---|---|---|---|---|
| free-run, no outputs | – | free | free | 3 (Line1 needs > 5 mA drive) |
| free-run + exposure_out | – | exposure_out | free | Line1 + Line3 |
| triggered on GPIO + exposure_out | free | trigger_in | exposure_out | **only Line1 (opto, > 5 mA)** |
| triggered on opto + exposure_out | trigger_in | exposure_out | free | Line3 |

**Wiring rules.**

- **Trigger into ace 2 GPIO:** use one MCU pin per camera input, or a 74LVC/HCT244-class buffer. The GPIO input sinks up to 5 mA at logic 0, so fanning one pin out to four cameras is up to 20 mA, beyond the RP2040's 12 mA maximum [BENCH: actual sink current].
- **Trigger into ace 2 opto (Line1):** use a driver giving 5–15 mA per camera. Pulse width is ≥ 100 µs unless [BENCH] shows less is enough.
- **Exposure feedback into a 3.3 V MCU:**
  - Pull the camera GPIO up to 5 V (2.2 kΩ).
  - Feed the MCU through a 5 V-tolerant buffer powered from 3.3 V (74LVC1G17).
  - **Never** put a 5 V-pulled camera output directly on an RP2040, Teensy 4 or ESP32 pin.
  - A 3.3 V pull-up sits at the bottom of Basler's "reliable" range.
- **Camera-primary on the ace 2:**
  - The primary's GPIO output needs an external 5–24 V pull-up.
  - Fan-out to opto inputs is ≈ 2–4 cameras within 50 mA.
  - Output polarity decides the secondaries' edge [BENCH].
  - The Setup **Test** button shows one secondary frame per primary frame.
- **FLIR BFS:**
  - Line3 accepts 3.3 V logic only. **Never drive it from a 5 V Arduino.**
  - Line0 opto needs 3.5–7 mA.
  - Line2's pin carries the camera's VOUT. Do not short it.
- **General:**
  - Shared ground.
  - 10 kΩ pull-downs on every trigger output.
  - Shielded twisted pair, ≤ 10 m.
  - **Never drive LEDs from an MCU or camera pin.** Use a logic-level MOSFET or a constant-current driver.
- **Sync breakout board (Phase 2, +2 pw).** It provides level shifting, buffered per-camera trigger outputs, opto-safe drive, exposure-feedback buffers, one illumination channel and BNCs for the DAQ. The schematic and BOM live in the repo.

### 6.9 Aligning with a DAQ we do not control

**Sync signal formats.** Each is emitted by the sync device, and `align` decodes each.

| Format | Status | Details |
|---|---|---|
| `allen-openephys-v1` | default | 32 bits, 30 ms bars, ≥ 10 s interval with jitter; compatible with open-ephys sync-barcodes and AllenSDK's decoder |
| `rsync` | supported | pyControl-compatible random-interval pulses |
| `square-1hz` | supported | |
| `long-bar` | non-standard, labelled as such | bar ≥ 2 frame periods; used only when there is **no** sync device, so that the camera itself can latch the barcode through `LineStatusAll` [BENCH: sampling instant, inverter behaviour, output lines visible] |

- **Why short bars are fine with a sync device.** The device timestamps barcodes and pulses on the same µs clock, so the alignment chain is DAQ barcode → device µs → pulse_index → frame. The camera never needs to see the barcode.
- **`recorder align <recording> --daq <file> --channel <name>`:**
  - matches barcodes or pulses;
  - fits the time mapping (linear, with residuals);
  - writes `alignment.json` and a residual plot;
  - refuses a barcode longer than the decoder window rather than zero-filling it.
- **Importer plugins** (entry point `recorder.daq_importers`): CSV/NPY first, then Open Ephys binary, SpikeGLX, Intan `.rhd`, NI TDMS, and pyControl/Bpod session files. A pyControl or Bpod rig's own Rsync pulses can serve as the reference.

---

## 7. Multi-camera (R5)

### 7.1 Modes

- **Independent:** each camera has its own START/STOP, folder, subject ID, clock mode and anchor.
- **Synced:** one clock and one START/STOP per group (§6.6). The per-camera buttons are greyed out and labelled with the reason.
- **Clock-shared independent:** described in §6.7.
- Groups and independent cameras can be mixed in one session (Phase 2).
- **One vendor per session; any of that vendor's models** in any mode (R11). Each camera uses its own model
  descriptor, and the compatibility matrix (§5.6) decides which cameras may form a synced group.

### 7.2 Shared resources and the invariants that must survive

**EncodeService invariants.**

1. **Bound per recording.** The encoder, preset, CRF and ffmpeg binary/version are fixed per recording at START and written to that camera's `session.json`. The scheduler **never substitutes** another encoder because a slot is busy.
2. **The join's "same encoder" key includes the ffmpeg version.** Recovery after an upgrade therefore either uses the recorded binary or goes through the approved mixed-encoder path.
3. **Fallback decisions are per camera.** A session-wide fallback answer is written into each **affected** camera's own `encoder_fallback`, and applies only to cameras whose GPU encode failed.
4. **Pausing is per job,** with a starvation limit.
5. **Questions never block the worker.** Affected jobs are parked while other cameras' jobs continue.
6. **Verification shares the same CPU budget.** The backlog guard counts unverified RAW across all cameras.

**RAM.**

- **Lock accounting is cumulative.** The working-set minimum = base + all live pools + headroom, recomputed on every allocate and free. (Today's code resets it per call, so only the last camera's pool would stay locked.)
- Each pool reports locked / partial / unlocked in its summary.
- A later independent camera gets min(share, available) and is refused below `POOL_MIN_FRAMES`.
- Pools are never shrunk during a recording.

**Fault tests:**

- A GPU failure on camera 1 of 3 leaves cameras 2–3 non-MIXED and joined.
- Three sequential pool locks all report fully locked.

### 7.3 Capacity planner ("can this PC do it?")

**Policy.** Every verdict is a **logged, overridable warning** (R5). There are only three hard capacity refusals, each because loss would be certain (setting validation, such as the 24 h duration cap of §7.7 and the trigger-fit checks of §6.6, is separate):

- (a) the free disk cannot hold one chunk plus the RAW backlog;
- (b) RAM is below the minimal single-camera pool;
- (c) **fixed duration only:** the disk cannot hold the configured duration plus the RAW backlog, unless verified offload with source deletion (§7.6) is configured and the planner shows it keeps up. A **free run** is never refused under (c): the planner shows the time until the disk reserve, and the recording stops cleanly there (§7.7).

**Checks:**

| Resource | Measurement | Example verdict |
|---|---|---|
| USB | payload incl. chunk bytes per camera, grouped by host controller (Windows SetupAPI, Linux sysfs, macOS ioreg, or pylon device path) vs ≈ 380 MB/s per Gen1 controller; warn when one camera > 70 % of a controller | "Cameras 1–3 share one controller: 288 of ~380 MB/s — tight" |
| Disk | 5 s sequential write + fsync on the target folder | "needs 96 MB/s, sustains 410 — OK" |
| Encoder | saved speed table × total pixel rate, per CPU preset and GPU encoder | "x265 faster: 1.1× real time for 3 cams — insufficient; NVENC 4.8× — OK" |
| **Verify** | decode + PSNR + MD5 throughput from `--bench` per codec × total fps | "verification needs 2.1 cores, 1.4 free after encoding — backlog grows ~40 GB/h" |
| GPU sessions | live N-session probe (Phase 1) | "NVENC allows 3 sessions; camera 4 will use CPU" |
| RAM | MemAvailable ∧ cgroup limit / GlobalMemoryStatusEx / psutil | "share 180 MB ≥ min 64 MB — OK" |
| CPU | encode threads + verify + acquisition MD5 vs physical cores | |

The dialog lists what to change: resolution, ROI, H.264 instead of H.265, a GPU encoder, fewer cameras, another controller, or a better PC. The override and every verdict are written to `session_group.json`.

### 7.4 Failure isolation and live recordings

- **One camera's failure never stops another.**
- **Session-wide questions are asked once,** for example "the GPU failed, use CPU for the affected cameras?".
- **Rejoining.** A camera that reconnects mid-run rejoins the clock; its pulse_index gap shows exactly which pulses it missed.
- **`.recording_active` becomes an OS lock, not only a marker.**
  - The writer holds it for the whole recording: on Windows, opened without `FILE_SHARE_DELETE` plus `LockFileEx`; on POSIX, `flock LOCK_EX`.
  - Every recovery path first tries a non-blocking lock and **skips the folder if the lock is held**. This applies to the startup scan, the recover dialog, `recorder recover` and `join_precheck`.
  - Today `--recover` runs before the instance check and unlinks markers unconditionally (L6814, L7153-7157). That is unsafe once several sessions or a headless recorder can run.

### 7.5 Output layout, alignment honesty, no padding

```
<output>/<session>/
    session_group.json                 # never "session.json" (that stays the per-recording marker)
    sync_events.csv                    # if a sync device was used (AppendFile, fsynced)
    events.jsonl
    <subject>_<camera>_<timestamp>/    # one folder per camera: v5.4 layout + schema_version
```

**Recovery and join discovery.**

- Both walk the tree recursively, up to depth 3.
- A recording is identified by `session.json` plus either `raw_staging/` or `chunk_*.mkv`. A group is identified by `session_group.json`.
- `recover` folds the device totals into each camera's summary, or `unknown: crash` when the totals are unavailable.

**Alignment honesty.**

- **Synced cameras** align exactly through `pulse_index`.
- **Independent cameras** align only through each camera's host anchor. Expected error = anchor error (~1–5 ms) + inter-camera crystal drift (≤ ~50 ppm, i.e. ≤ 180 ms per hour). `check` reports this bound.
- For tighter alignment, record each camera's `exposure_out` on the sync device or DAQ, or use clock-shared independent mode.

**No padding, anywhere.** No placeholder, duplicate or interpolated frame is ever written to a video, CSV or NWB file. Synced cameras may therefore end with different frame counts.

### 7.6 Long and unattended recordings

- **`rotate_every`** (off / N hours / at local time HH:MM, e.g. lights-on):
  - closes the current recording at a frame boundary and opens the next with no lost frame;
  - FrameID, pulse_index and the anchor continue across files;
  - each file is joined and verified while the next one is recording;
  - the disk pre-flight then uses (rotation size + backlog) and the offload rate.
- **`recorder offload <session> <dest>`:**
  - copies the session and writes a SHA-256 manifest;
  - runs `check` on the destination;
  - marks the source `offloaded_verified`;
  - deletes the source only with `--delete-source`, after a verified copy.
- **Schedules** (Phase 2): `recorder record --profile P --start-at 19:00 --stop-at 07:00 --repeat daily`.
  - A GUI "arm schedule" keeps the PC awake and runs the pre-flight 5 minutes before the start.
  - A missed start is logged as an error.
- **Optional alerts** on error: desktop notification, webhook or SMTP; off by default.
- **Self-check warnings** for pending OS updates and reboot policy (Windows Update active hours, unattended-upgrades).

### 7.7 Recording duration

Owner decision (2026-12-02). Every recording has a duration mode, set per independent camera or per synced
group, saved in the profile and written to `session.json`:

- **Free run** (a duration mode; independent of the `free-run` clock mode in §6.1, which only says what times the
  frames — any clock mode can use either duration mode). It records until STOP, a scheduled stop (Phase 2), or the clean stop at the disk reserve.
  There is no time limit; `rotate_every` (§7.6) is recommended for long runs.
- **Fixed duration.** Any value from 1 s to **24:00:00** (HH:MM:SS). Values above 24 h are refused in the
  UI, the profile validator and `recorder record`.
- **Default for new profiles:** a fixed 05:00:00, as v5.4's first-run safety stop did, until the owner
  chooses otherwise.

**How it works.**

- **Frame-exact stop.** A fixed duration ends on the first frame whose camera time reaches start +
  duration. The host-clock check stays only as a backup while a camera is disconnected, as in v5.4
  (`check_max_duration`). The stop reason (`duration_reached`, `user`, `disk_reserve`, `shutdown`, …) is
  recorded.
- **Independent and clock-shared cameras** each count the duration from their own first recorded frame (after the
  armed state, for `start_stop_in`), on their own camera clock; RECORD ALL does not make their stops simultaneous.
- **Synced groups** have one duration for the whole group. With a sync device, the device stops after exactly
  round(duration × programmed rate) pulses, so every member ends on the same pulse index. In camera-primary mode
  the primary's camera time decides, and the secondaries stop when its pulses stop. With an external clock we
  cannot stop, the group stops on the first shared pulse_index whose time on the reference camera reaches the duration; without
  a shared pulse_index (§6.2), each camera stops on its own clock and `check` reports the stop skew.
- **Rotation** (§7.6) never resets the duration: a fixed duration spans every rotated file of one recording.
- **Pre-flight.**
  - *Fixed durations:* disk and RAM are sized for the chosen duration, and hard refusal rule (c) in §7.3
    applies (it is lifted only by a configured verified offload with source deletion that the planner shows keeps up).
  - *Free run:* the planner shows the estimated time until the disk reserve is reached. That is a warning,
    never a refusal.
- **Clean stop at the disk reserve** (free run and fixed duration alike). The reserve is one chunk plus the RAW
  backlog, recomputed per chunk and per volume. When free space falls to it, every recording writing to that
  volume stops cleanly at a frame boundary (a synced group stops together, §6.6), then finishes encoding and
  verification and joins. It is logged as `disk_reserve`, not as a loss. This replaces v5.4's "disk full: the
  writer keeps retrying" behaviour (v5.4 user guide, failure table). The retry-while-buffering path stays only
  as a fallback when space vanishes faster than the reserve check (e.g. another program fills the disk); frames
  lost there are counted with cause `disk_full`. The fault suite (§12.2) tests both paths, and the "What changed
  for v5.4 users" page (§10.4) states the change.
- **v5.4 compatibility.** In v5.4, `00:00:00` silently meant "no limit". The new UI makes free run an
  explicit choice, and the settings import maps v5.4's `max_duration` to fixed or free run accordingly.

---

## 8. GUI (R4)

### 8.1 Four levels, few windows

1. **Record** (default view):
   - camera tiles, each with live view, name, **subject ID (required before RECORD enables)**, state chip and RECORD/STOP;
   - session folder;
   - profile dropdown;
   - RECORD ALL / STOP ALL;
   - one plain-language status line per camera;
   - the banner.
2. **Setup** (per camera):
   - **Image:** exposure, gain, fps, resolution, ROI drawing, view brightness.
   - **Recording:** format and quality preset, including an "archive" preset (§11).
   - **Sync:** clock mode, device, and line roles, with the line-budget table and wiring diagram.
   - **Test buttons:** *pulses arriving?*, *TTL inputs live*, *exposure-out seen by device?*, *secondary follows primary*.
3. **Advanced:** every tunable, generated from the settings schema (§8.2), and a raw node browser (writes sit behind a warning). Non-default values are highlighted and each has a reset; every change is logged.
4. **Diagnostics:**
   - today's status lines;
   - per-resource gauges;
   - capacity verdicts;
   - the decision queue;
   - the log.

**Windows (the other half of R4).** Modal dialogs are reserved for decisions that block recording. Everything else becomes a **non-modal item** in the banner and the Diagnostics queue, with a default action and a timeout: recovery found, encoder fallback offered, capacity verdicts, update pending. There is **one item per decision**, even with N cameras. Pop-out views per camera remain.

**Profiles** are complete experiment configurations:

- created in Setup and chosen in Record;
- locked while recording;
- saved as TOML both next to the data and in the user config directory.

**Accessibility and docs.**

- Every state is shown with text and an icon, never by colour alone.
- The UI is keyboard-operable and HiDPI-aware.
- Strings live in one module (i18n itself is out of scope).

### 8.2 One settings schema

There are about 60 tunable constants today, and each can only be changed by editing the code. In v6 each setting is described once by a schema entry:

- name, type, unit, range, default, help;
- scope: camera / session / app;
- whether it needs a restart, and whether it is advanced.

That schema then drives:

- the Advanced panel;
- profile validation;
- `recorder settings --list`;
- the non-default values written to `session.json`.

### 8.3 Toolkit: **Qt (PySide6-Essentials) — approved by the owner, 2026-12-02**

The comparison that led to the decision:

| | Keep Tk | Qt (**PySide6-Essentials**, LGPL) |
|---|---|---|
| Multi-camera live view | PIL → PhotoImage per frame; CPU-heavy at 4+ tiles | QImage/OpenGL, cheap |
| Docking/pop-outs | hand-made Toplevels | built in |
| HiDPI, Wayland, macOS | weak; Tk 9 moving on macOS | native |
| Platform caveats | python3-tk on system Python | `libxcb-cursor0` on X11 (self-check); aarch64 wheels need glibc 2.39 (not Ubuntu 22.04 arm64) |
| Size / effort | 0 / GUI completion ≈ 4 pw | +~100–150 MB / ≈ 7–9 pw |

**Consequences of the decision.**

- The Tk UI is kept only until Phase 1's Qt GUI replaces it, within the same release.
- Phase 1 builds the Record view, Setup essentials, the generated Advanced panel and the model library window in Qt; Phase 2 completes Diagnostics, test buttons and accessibility.
- The camera model library window (§5.6) is Qt from the start.
- Only LGPL modules (PySide6-Essentials) are allowed; GPL/commercial Qt add-ons are banned. Charts use
  pyqtgraph (MIT).
- Licence obligations for bundled builds: unmodified, replaceable shared libraries (never a static or
  one-file freeze), licence texts, notices in the About box, and the Qt/PySide source attached to each
  Release ([LICENSING.md](LICENSING.md)).

---

## 9. Cross-platform core (R9)

### 9.1 Findings

- **Startup blockers.** Only two things stop the program starting on Linux: the top-level `import tkinter` and `import cv2` (non-headless OpenCV needs libGL).
- **Silent no-ops.** Everything else is worse than a crash: about 25 Windows helpers silently do nothing elsewhere. The self-check still prints OK for some of them, for example "sleep blocked".
- **USB buffers.** `usbfs_memory_mb` is 16 MB by default.
- **No Intel/AMD GPU encoding on Linux.** There is no VAAPI path.
- **SIGTERM** (logout, shutdown, `systemctl stop`) kills the process without a clean stop.
- **Case-folded job keys.** Job keys use `.lower()`, which collapses `Cam1` and `cam1` on case-sensitive filesystems.

### 9.2 Platform services: one interface, honest status

Each service reports **ok / degraded(reason) / unavailable(reason)** to the self-check, the log and `session.json`. No service may silently do nothing.

| Service | Windows | Linux | macOS |
|---|---|---|---|
| keep awake | ExecutionState + PowerRequest (today) | one logind **block** lock, `what="sleep:idle:shutdown:handle-lid-switch"`, held as a raw fd (jeepney ≥ 0.8, `enable_fds=True`, fd kept until stop; verified via `ListInhibitors`); ScreenSaver.Inhibit when present; if polkit refuses (SSH/headless) → **delay** lock + `PrepareForShutdown` → degraded | IOPMAssertion (ctypes) / `caffeinate -i -w` |
| shutdown / signals | WM_QUERYENDSESSION | SIGTERM/SIGHUP/PrepareForShutdown → clean stop (§9.3); signals delivered via `signal.set_wakeup_fd` watched by the UI loop | quit handler |
| priority | HIGH / thread priority | `setpriority`; `sched_setscheduler` with CAP_SYS_NICE else degraded; ffmpeg via `nice -n 10 ionice -c3` | best-effort |
| child lifetime | Job object | **one long-lived spawner thread** for all ffmpeg (PDEATHSIG fires on the *forking thread's* exit); PDEATHSIG set in the child with a `getppid()` check; plus `<recording>/.encoders.pid` and orphan kill before `recover` touches a folder (all OSes); SIGCONT before any terminate | pid file + orphan kill |
| pause encoder | NtSuspendProcess | SIGSTOP/SIGCONT | same |
| lock RAM | VirtualLock (cumulative, §7.2) | `mlock` within `RLIMIT_MEMLOCK` (default 8 MiB → degraded; `doctor linux` prints the limits.conf/systemd line) + pre-fault | best-effort |
| available RAM | GlobalMemoryStatusEx | MemAvailable ∧ min(cgroup v2 `memory.max` along `/proc/self/cgroup` path; "max"; v1 `memory.limit_in_bytes`) | psutil |
| OOM | – | raise ffmpeg children's `oom_score_adj`; never claim to lower ours without CAP_SYS_RESOURCE | – |
| preallocate | SetFileInformationByHandle | `fallocate` via ctypes — **no zero-fill fallback**; skip + warn on NFS/CIFS/FUSE; btrfs warning | skip |
| durable write | fsync | fsync file + **directory** after `os.replace` | **`F_FULLFSYNC`** |
| filesystem checks | GetVolumeInformation, FAT 4 GiB | `/proc/self/mountinfo`; vfat/exfat 4 GiB cap; NFS/CIFS warning | statfs |
| OS-drive reserve | drive letter | same `st_dev` as `/` | same |
| single instance | named mutex | `flock` in the runtime dir (per-recording locks in §7.4 are the safety mechanism) | same |
| restart pending | registry | `/var/run/reboot-required` | – |
| power / battery | GetSystemPowerStatus | `/sys/class/power_supply` | `pmset -g batt` |
| GPU names | WMI | `/sys/class/drm`, `lspci`, `nvidia-smi` | `system_profiler` |
| USB topology | SetupAPI | `/sys/bus/usb/devices` | `ioreg` |
| camera access | Basler driver present | udev rule present; `usbfs_memory_mb` ≥ Σ camera buffers + 25 %; device openable; USB autosuspend off; xHCI LPM note | – |
| path keys | `normcase` | case-sensitive | `normcase` |

### 9.3 Shutdown accounting

On SIGTERM, SIGHUP or `PrepareForShutdown`, for each camera:

- append and fsync a `stop_requested` event that records how many frames are still in the pool;
- drain to disk for whatever time is available;
- write `frames_lost_at_shutdown` with cause `shutdown`.

Frames still in RAM at a forced stop are **counted as lost, never silently dropped**. They are the tail of the recording, so no FrameID gap would reveal them. RAW already on disk is finished later by `recover`.

### 9.4 Encoders and ffmpeg

- **GPU encoders.** **VAAPI** (Intel/AMD Linux) and **VideoToolbox** (macOS) go behind the existing probe → encode → decode → verify gate.
  - VideoToolbox is compiled into the encoder list but stays unverified until a Mac user runs `self-check`. It is not part of any exit criterion.
  - The NVENC N-session probe is part of Phase 1 (multi-camera).
- **ffmpeg discovery order:** explicit setting or `IMAGEIO_FFMPEG_EXE` → bundled imageio-ffmpeg → system. ffprobe is never required. On macOS, a SIGKILL of the bundled binary is detected and the fix is printed.
- **Pin bump: imageio-ffmpeg 0.6.0 → 0.8.2** (ffmpeg 7.1 → 9.0.2 on both Windows and Linux).
  - This is a separate Phase 2 work item (1 pw, §13.2 Encoders), done after re-qualifying with `--bench` and the PSNR/bias gate on real footage.
  - The join key carries the ffmpeg version (§7.2).
- **Latent bugs to fix:**
  - a version-aware `-fps_mode` / `-vsync` in the GPU probe and the bench;
  - `-nostdin` / `stdin=DEVNULL` on every ffmpeg call;
  - `_find_exe` must check `os.X_OK`.

### 9.5 Dependencies

- **Imports.** Use `opencv-python-headless` everywhere. Tk/Qt are imported lazily, by the GUI entry point only.
- **Version ranges** (§10.5): `numpy>=1.26,<3` and `opencv-python-headless>=4.11,<6`.
  - Because `cv2.norm` is on the verification path, CI runs the golden verify suite against **both** the latest lock and the Python 3.10 + NumPy < 2 (PySpin) lock.
- **Settings and logs** move to platformdirs user directories. A `portable.txt` marker keeps the portable build self-contained.

---

## 10. Packaging and install routes (R8)

### 10.1 Layout

```
pyproject.toml                      # hatchling>=1.27 (PEP 639 / Metadata 2.4); version from src/camrec/__init__.py;
                                    # license = "BSD-3-Clause", license-files = ["LICENSE"], no "License ::" classifier
src/camrec/                         # placeholder package name (see README "The placeholder name")
    __init__.py  __main__.py  cli.py
    core/  controller/  drivers/  sync/  platform/  ui/  settings/  export/
    resources/                      # udev rules, .desktop, icons, firmware .uf2/.hex + manifests (importlib.resources)
firmware/                           # sync pack sources (built artefacts copied into resources/ at release)
packaging/windows/                  # build_portable.ps1, install.ps1 … (moved)
packaging/linux/                    # portable tarball script
tests/
basler_ir_recorder.py               # shim → camrec.cli:main (START .bat, CHECK .bat keep working)
```

**Repository.** `D:\Github_clone\camrec`, to be pushed to GitHub. It was initialised on 2026-12-02 with the
unchanged v5.4 program as its first commit. The lab's production copy in the original folder is not touched
by this work.

**Naming in this plan.** `recorder` stands for the console script. Its real name follows the package:
`camrec` for now (`camrec self-check`, `camrec-gui`).

### 10.2 Entry points and CLI

**Commands.**

- **`recorder`** is a **console script**. With no subcommand it opens the GUI; with one it runs the CLI.
- **`recorder-gui`** is a **gui-script** for shortcuts. Under pythonw, stdout and stderr go to the log.

**Subcommands:**

- `self-check [--cameras N]`
- `record --profile P [--duration HH:MM:SS | --free-run]` (overrides the profile's duration mode; values above 24:00:00 are refused, §7.7)
- `recover`
- `check`
- `align`
- `timing-report`
- `bench`
- `export-nwb`
- `offload`
- `settings`
- `flash`
- `doctor linux|flir|macos`

**v5.4 compatibility.** The legacy flags `--self-check`, `--recover <dir> [--mixed …]`, `--timing-report` and `--bench` remain aliases until the owner decides to drop them. Each prints a one-line deprecation note, and golden CLI tests cover them.

### 10.3 pip from a local clone

```
git clone <repo> && cd <repo>
uv venv --python 3.12 .venv   (or: python -m venv .venv)
.venv\Scripts\activate          |  source .venv/bin/activate
pip install -e ".[basler,gui,linux]"
recorder self-check
recorder
```

**Extras:**

| Extra | Contents |
|---|---|
| `basler` | pypylon |
| `genicam` | harvesters, genicam |
| `gui` | PySide6-Essentials (the interim Tk UI, replaced in Phase 1, needs no extra) |
| `linux` | jeepney |
| `nwb` | pynwb, neuroconv (pinned) |
| `dev` | test and build tools |

**`flir` is documented, not an extra:** `recorder doctor flir` checks that the SDK and the wheel match, and prints the manual steps.

**Linux first run:** `recorder doctor linux` **prints** the exact sudo commands for the following, then re-checks:

- the udev rule (`69-recorder-cameras.rules`: Basler `2676`, FLIR `1e10` [BENCH: verify IDs], `TAG+="uaccess"`, `power/control=on`);
- usbfs sizing, persisted;
- the `render` group;
- memlock limits.

### 10.4 Upgrading from v5.x

1. **Settings.** v6 imports the old `recorder_settings.json` into platformdirs, records `migrated_from`, and keeps the old file.
2. **Old recordings.** Every v5.x folder is readable: a missing `schema_version` is treated as `0.x` (v5.4) through a tested legacy adapter. The golden suite includes a real v5.4 folder and a v5.4 crash folder.
3. **Install.** v6 installs **side by side** with v5.4: its own install folder (default `C:\<packagename>`), its own uninstall registry key, shortcuts and settings folder. It never uninstalls, upgrades or writes into a v5.4 install or its `recorder_settings.json` (settings import only copies), so the lab's v5.4 keeps working for current use. Retiring v5.4 is a separate, manual step once the lab decides to switch.
4. **Docs.** A "What changed for v5.4 users" page.

### 10.5 One source of truth for three routes

- **Version:** one literal, `__version__ = "0.1"` at the start of Phase 1. **It is bumped only when the owner asks** — never automatically by a phase, release or tool. Builds with the same version are told apart by a build id (git commit hash plus a dirty flag) stored next to the version in `session.json`, `.camdesc.zip` manifests and the About box; the build id is not a version. Recording-format and descriptor `schema_version` numbers are separate and follow their own rules (§11).
- **Dependencies:** pyproject ranges, plus lock files generated by `uv pip compile`: per platform for the portable builds, and an extra Python 3.10 / NumPy < 2 lock for PySpin.
- **Portable build:**
  - `build_portable.ps1` **installs the built wheel** into the runtime;
  - it keeps `app\basler_ir_recorder.py` as the shim;
  - it reads the version from the installed package's metadata;
  - it must pass the existing `--self-check` step.
- **CI** builds the wheel, installs it into a clean venv and runs the golden suite on every change.
- **Linux portable route:** a **uv tarball** (runtime + wheel + `doctor linux`). AppImage is not used: it cannot install udev or usbfs settings, needs libfuse2, and mounts read-only.

### 10.6 Licences

**Decision: our code is BSD-3-Clause.** The full analysis, dependency table, firmware licensing and
contributor rules are in [LICENSING.md](LICENSING.md).

- **Why BSD-3.** BSD-3 and MIT were the only candidates that conflict with no dependency and can be
  combined into both GPL-2 and GPL-3 projects without copyleft friction (MPL-2.0 adds file-level copyleft). BSD-3 matches the NWB/neuro stack.
- **Why not GPL/LGPL.** Our process loads the proprietary pylon runtime (inside the pypylon wheel), PySpin,
  and the no-modification GenICam runtime, so GPL/LGPL for our code would conflict.

**What this changes in distribution.**

| Component | Licence | Rule for bundled builds |
|---|---|---|
| ffmpeg (imageio-ffmpeg's binary) | GPL-3.0, static | **do not ship the gyan.dev build**: we cannot provide its complete corresponding source. The imageio-ffmpeg wheel itself contains this binary, so bundled builds **strip `imageio_ffmpeg/binaries/`**. Default: the installer or first run downloads ffmpeg from the upstream builder and sets `IMAGEIO_FFMPEG_EXE`. Alternative: ship a BtbN `gpl` build together with every source tarball. ffmpeg stays a subprocess, never in-process |
| pypylon (binding code + **proprietary pylon runtime**) | BSD-3 + Basler pylon EULA | **prefer not to bundle**: install it from PyPI at install or first run, so the user accepts Basler's EULA directly. Bundling only after tech-transfer sign-off |
| Qt / PySide6-Essentials | LGPL-3.0 | unmodified, replaceable shared libraries; licence texts; About-box notices; Qt source attached to each Release |
| Spinnaker / PySpin, any `.cti` producer | vendor EULA | never in the repo, the Release assets or the installer (CI check) |
| Firmware cores (Arduino LGPL-2.1, Pico SDK BSD-3, Teensy MIT-style) | as listed | LGPL text, our sketch source, and the pinned core source in the Release |

`THIRD_PARTY_LICENSES/` is generated in CI from the lock file using PEP 639 metadata. CI fails on
GPL-only, AGPL, non-commercial or unknown licences.

---

## 11. Standards and conventions

| Area | Standard | Our use |
|---|---|---|
| Camera features | GenICam SFNC + PFNC (versions pinned in Phase 1, driver contract) | backend vocabulary; each recording stores DeviceSFNCVersion, TL/producer and SDK versions. GenDC/multi-part: out of scope |
| NWB | **NWB ≥ 2.9**: `ImageSeries` with `external_file`, `format="external"`, relative paths, `starting_frame` ([0] for joined files; cumulative only when referencing chunks), per-frame `timestamps`; `DeviceModel` per camera model + `Device` per camera (serial, fw, SDK, interface); sync device as a `Device` | `export-nwb --timebase {host-utc \| camera:<serial> \| daq:<alignment.json>}` — default daq if an alignment exists, else host-utc; mapping + residuals stored; per-camera `frame_metadata` DynamicTable; TTL/sync edges via ndx-events; alignment.json + summary embedded; shipped `RecorderVideoInterface` subclassing neuroconv's `ExternalVideoInterface` and calling `set_aligned_timestamps` |
| Archive | nwbinspector (with `[video]`) accepts H.264/VP8/VP9/AV1 and FFV1; **HEVC is a best-practice violation** [BENCH/CI: confirm] | "archive" profile (H.264 or FFV1); `export-nwb --archive` transcodes HEVC with a re-run PSNR gate; otherwise the codec warning is recorded. MIXED files are transcoded or referenced by verified segments |
| BIDS | BEP 047 (proposed) | no commitment until merged; re-check each release |
| Timing in video | container keeps the exact 1/fps grid (deterministic join/verify); true timing in CSV, NWB, optional mkvmerge v2 remux | in-stream SEI timestamps rejected for v6 (no ffmpeg CLI path) |
| Metadata | JSON Schema 2020-12; `$schema` + `schema_version` (SemVer) in every JSON; schemas shipped with stable `$id` | readers accept all majors ≤ current; no `schema_version` = 0.x (v5.4 data) via legacy adapter; new files start at `schema_version` 1.0.0; the app version (0.1, §10.5) is unrelated; `check` validates |
| Logs | human log + **`events.jsonl`** (OTel-log-model-style keys: time_unix_nano, severity_text, body, attributes{camera_serial, session_id, component, event}); stable event catalogue | Diagnostics and `check` read events.jsonl, never the human log; no OTel SDK dependency |
| Config | TOML profiles validated by the settings schema | |
| Packaging | PEP 517/621, entry points, platformdirs, importlib.resources | |
| Code | ruff, type hints, pytest, GitHub Actions matrix | |
| Docs | user guide per view, one wiring quickstart per pack, "first synced recording in 15 min", troubleshooting from self-check messages | shipped per phase |

---

## 12. Testing and verification

1. **Characterisation: golden equivalence, not byte identity.** v5.4 behaviour is frozen through `PYLON_CAMEMU` (selected by serial), the `fakepylon` double and the real camera. Compared:
   - byte-identical: RAW MD5s, frame_id and camera_ts columns, frame counts;
   - FFV1: identical decoded MD5s and join packet hashes, with ffmpeg `-threads` pinned in test mode;
   - lossy codecs: PSNR/bias within the gate;
   - all other CSV/JSON fields: equal after normalising a **declared volatile-field list** (system_time_ns, *_utc, anchor_host_ns, latency_us, folder timestamps, ffmpeg version tags). An injectable clock and thread count make this possible.
2. **Fault-injection suite:**
   - drops and reconnects;
   - missed triggers and a 10 s trigger pause;
   - GPU failure mid-run (mixed path);
   - disk full and slow disk;
   - crash mid-chunk, then recover;
   - **SIGTERM mid-recording** (counted tail loss);
   - sleep/resume;
   - `recover` against a **live** recording (must touch nothing);
   - 3-camera crash recovery from the output root;
   - a v5.4 crash folder;
   - 72 h with 24 h rotation (fake driver).
3. **Driver conformance suite** (§5.2) against basler, fake and genicam.
4. **CI matrix:**
   - platforms: Windows x64, Ubuntu 22.04/24.04 x86_64, Ubuntu arm64, macOS 14 arm64;
   - unit tests, wheel install, and `self-check` with the fake driver;
   - `--bench` on a small committed RAW fixture;
   - the golden suite on both lock files;
   - `nwbinspector[video]` on exported fixtures;
   - `dandi organize --update-external-file-paths` followed by `check` against the NWB file alone.
5. **Hardware-in-the-loop bench:**
   - an RP2040 and an AVR board in loopback: the device pulses the camera and reads its exposure-out back;
   - 1 h runs with forced missed triggers, a cable pull and a USB unplug;
   - the 4-count audit must pass on both;
   - timestamp residuals are reported against each pack's `edge_res_us`.
6. **High-speed check:** a 500 fps ROI burst for 60 s on 2 cameras with RP2040 — 0 loss and verification passes. Record the measured maximum fps per tested PC.

---

## 13. Roadmap: two phases

Owner decision (2026-12-02): the work is done in **two large, merged developments**, not many small
phases. Each phase is one development and **one release**. Inside a phase the work streams are built
together; only a few hard dependencies fix their order (marked "first" / "after").

The lab keeps using v5.4 throughout, and the new recorder installs side by side (§10.4). That is what makes
two big releases safe: nothing in the lab depends on an intermediate release.

### 13.1 Phase 1 — Core recorder (≈ 48–59 pw)

Everything the owner's priorities need, in one release:

- multi-camera, independent and synced;
- mixed models of one vendor;
- the serial Arduino trigger;
- Linux + Windows;
- pip from a clone;
- the Qt GUI;
- free-run or fixed-duration recording up to 24 h.

| Work stream | Content | pw |
|---|---|---|
| **Foundations** (first) | repo (done 2026-12-02); GitHub remote + CI; pyproject + src layout + shim; version `0.1` (§10.5); `recorder` / `recorder-gui` entry points with `self-check`, `recover`, `timing-report`, `bench`, `settings` (§10.2); legacy CLI aliases; platformdirs + settings import; lazy GUI imports; headless OpenCV; ffmpeg latent fixes (§9.4); `fakepylon` + CAMEMU golden suite; injectable clock/threads; fault suite; `node()` → `IsAvailable` audit; `schema_version` + legacy adapter; `events.jsonl`; commit `AUDIT_landscape.md` (§2) | 6–7 |
| **Settings schema + profiles** | schema, TOML profiles, `recorder settings`; feeds the generated Advanced panel | 3–4 |
| **Controller extraction** | session lifecycle, encoder ownership, recovery scan, decision policy (GUI + headless), power hooks, status snapshots; `recorder record --profile`; recording lock (§7.4) | 3–4 |
| **Driver contract + camera model library core** | CameraDriver + basler + fake; conformance suite; capability-driven audits; config snapshots; descriptors (§5.6): schema, dialect presets, matching, probe (both tiers), record tests R1–R8, `recorder models` CLI, built-in a2A2048-114umBAS descriptor | 7–9 |
| **Multi-camera** (after the driver contract) | CameraSession ×N; EncodeService invariants; RAM accounting; capacity planner; session layout + recursive recovery; failure isolation; frame-tap interface; `rotate_every`; NVENC N-session probe; **mixed Basler models** | 8–10 |
| **Recording duration** | free run or fixed duration up to 24 h, per camera or per synced group (§7.7) | 0.5 |
| **Camera I/O + external clock** | §16 bench items 1–5 and 9 (first); line roles + budget; exposure_out; LineStatusAll; counters; events; external mode; pulse_index accounting (§6.5); sync tests S1–S3 | 4–5 |
| **Sync device (Arduino)** | SyncLink v1 host; `synclink-avr` pack; `recorder flash` with the `firmware_sha256` check (§6.3); synced groups with the §6.6 handshake (mixed Basler models allowed); `start_stop_in` with the armed state | 3–4 |
| **Linux core** | platform services (§9.2, Windows and Linux columns) with honest status; shutdown accounting (§9.3); ffmpeg discovery; Linux self-check + `doctor linux`; OS-update / reboot-policy self-check warnings (§7.6); udev/usbfs; install docs and the "What changed for v5.4 users" page (§10.4) | 5–6 |
| **Qt GUI** (replaces Tk) | Record view with camera tiles and per-camera pop-outs; Setup essentials (image, recording, duration, sync roles); generated Advanced panel with the raw node browser (writes behind a warning, §8.1); non-modal decision queue; camera model library window with the unknown-model flow and compatibility matrix | 5–6 |
| **`recorder check` (single recording)** | COMPLETE and TIMING verdicts with non-zero exit (§2 item 7, §6.5), schema validation | 1 |
| **Lab build** | pip from clone (Windows, Linux); Windows portable/Setup.exe built from the package, installing side by side with v5.4, for in-lab use (licence notes in §10.6 apply before any outside distribution) | 1 |
| **Soaks** | 8 h on Windows and on Ubuntu | 1 |

**Hard dependencies inside Phase 1.**

- The golden test suite comes first, before any code moves.
- The Controller and the driver contract come before multi-camera and the Qt GUI.
- Camera I/O comes before the sync device.

**Phase 1 exit criteria** (all must pass on the release build):

1. **Behaviour preserved.** Golden equivalence with v5.4 on the a2A2048 (§12.1). Legacy CLI flags still work.
2. **Multi-camera, independent.** At least 2 cameras (CAMEMU + fake + the real Basler; a second real Basler, ideally another model, when available) record and stop independently. Unplugging one leaves the others untouched. A power cut during a 2-camera session recovers every RAW chunk.
3. **Triggered recording.** An external pulse source (any Arduino running a fixed-rate sketch, §6.2) gives frames equal to pulses. Injected missed triggers and a 10 s pause give exact `frames_missing` with cause `missed_trigger`, `cfr_ok=False`, and unchanged `measured_fps`.
4. **Synced group through `synclink-avr`.** The device's pulse count equals each camera's frames, and the first frame of every camera carries the expected counter.
5. **Recording duration.**
   - Fixed durations of 10 s, 1 h and 24 h (the 24 h case runs in the fake-driver suite) stop on the frame where camera time reaches the duration.
   - A free run stops cleanly on STOP and on reaching the disk reserve.
   - Both produce verified, joined videos.
6. **Linux.** An 8 h soak on Ubuntu 24.04 (dual-boot on the lab laptop) passes the same verification as Windows.
7. **Camera model library.** The a2A2048 descriptor reaches L3 record scope and L3 sync scope (S1–S3). An unknown Basler model can record as "provisional" and be added through the window.
8. **Installs.** pip from a clone works on Windows and Linux. The lab Setup.exe installs next to v5.4 without touching it.

### 13.2 Phase 2 — Extensions and distribution (≈ 23–30 pw; ≈ 30–37 with optional items)

| Work stream | Content | pw |
|---|---|---|
| **More vendors** | genicam driver (first test: the owner's Basler via Basler's GenTL producer); optional native PySpin driver with `recorder doctor flir`; the Python 3.10 + NumPy < 2 lock file and the golden suite on it (§9.5); FLIR dialect presets and descriptors. The FLIR part waits for the deferred `.cti` check | 4–5 |
| **Pixel formats** | Mono10/12/16, Bayer, RGB through pool, encode, verify and preview | 3–4 |
| **Encoders** | ffmpeg pin bump 0.6.0 → 0.8.2 with re-qualification (ffmpeg version in the join key); VAAPI (+2, needs a VAAPI test machine); VideoToolbox, compiled in but unverified without a Mac | 1 (+2) |
| **More sync** | `synclink-rp2040` reference pack (+ Teensy/ESP32 at 1.5 each, optional); camera-primary and clock-shared modes; synced groups and independent cameras mixed in one session (§7.1); closed-loop exposure-feedback audit on N cameras; TTL inputs; `illum_out`; sync tests S4–S6 | 3–4 (+3) |
| **Alignment + standards** | barcodes/Rsync; `align` + importers; `check` SYNCED and cross-camera verdicts; NWB export + neuroconv interface + `export-nwb --archive` and the "archive" recording preset (§11); offload; schedules + alerts; sync breakout board (+2) | 5–7 (+2) |
| **GUI completion** | Diagnostics view and gauges; Setup test buttons; accessibility; MJPEG tap viewer (optional) | 3–4 |
| **Distribution** | public-ready builds per §10.6: no bundled gyan ffmpeg (first-run download or BtbN + sources), pypylon installed from PyPI, generated `THIRD_PARTY_LICENSES`, licence CI gate; Linux uv tarball; macOS best-effort: §9.2 macOS services, `doctor macos`, bundled-ffmpeg SIGKILL detection with the codesign hint, pip docs; release checklist | 3–4 |
| **Soaks** | 8 h on Windows and on Ubuntu | 1 |

**Phase 2 exit criteria:**

1. **genicam driver.** It records the owner's Basler. When a FLIR BFS is available, it is qualified to L3 record scope.
2. **Pixel formats.** A golden case per pixel format passes verification.
3. **Hardware-in-the-loop with the RP2040.** The 4-count audit passes for 1 h with forced faults.
4. **Clock-shared mode.** Two cameras started 10 min apart agree on `pulse_index`.
5. **Alignment.** `align` maps a 1 h DAQ recording of our signals to less than one frame of residual. The NWB export passes nwbinspector.
6. **Distribution.** The public Setup.exe/zip contain no gyan ffmpeg and no pypylon, and pass self-check after first-run setup.
7. **High speed.** A 500 fps ROI burst for 60 s on 2 cameras with the RP2040 loses 0 frames and passes verification; the measured maximum fps per tested PC is recorded (§12.6).

**Totals.** Phase 1 ≈ 48–59 pw. Phase 2 ≈ 23–30 pw, or ≈ 30–37 with optional items. All together ≈ 71–89, or ≈ 78–96 with optional items.

### 13.3 Exit tests with current hardware → full exit when hardware arrives

| Phase | Exit possible now | Full exit needs |
|---|---|---|
| 1 | Windows laptop + 1 Basler + CAMEMU + fake; any Arduino (fixed-rate sketch and `synclink-avr`); dual-boot Ubuntu 24.04 for the Linux soak | GitHub repo for CI; a 2nd Basler (ideally another model, R11) for 2–4 real cameras × 8 h; a dedicated Ubuntu PC for the Tier-1 claim |
| 2 | genicam on the owner's Basler; RP2040 HIL bench; CSV/NPY importer with an RP2040 acting as "DAQ" | FLIR BFS (borrowed); Teensy for its pack; lab sample files for Open Ephys / SpikeGLX / Intan |

### 13.4 Scope triage

**In v6:** everything listed in §13.1 (Phase 1) and §13.2 (Phase 2).

**Out of scope for v6** (decision recorded here):

- **Network control API.** The Controller interface stays stable, but it is not exposed over the network.
- **Harp firmware build.**
- **Multiple arenas per camera.** A single video plus post-hoc cropping covers it.
- **i18n.**
- **BIDS export.**
- **Pre-trigger ring buffer.**
- **In-stream SEI timestamps.**
- **GenDC.**

---

## 14. Risks

| Risk | Mitigation |
|---|---|
| Refactoring a 7,172-line file with no tests breaks a guarantee silently | golden + fault suites first in Phase 1, before any code moves; driver conformance suite together with the driver contract (Phase 1) |
| Triggered modes undercount loss or mistime video | §6.5 pulse_index accounting + Phase 1 exit criterion 3: injected misses and a 10 s pause give exact `frames_missing`, `cfr_ok=False`, unchanged `measured_fps` |
| Multi-camera breaks recovery or encoder invariants | §7.2 invariants, §7.4 locks, §7.5 recursive discovery, each with a named fault test |
| Linux page cache / overcommit / OOM / logind limits | MemAvailable+cgroup cap; pre-fault + mlock with honest degraded status; shutdown accounting; 8 h soak gate |
| ffmpeg 7.1 → 9.0.2 changes output | separate Phase 2 work item; `--bench` + PSNR gate; version in join key |
| PySpin's Python/NumPy constraints | GenTL route preferred (pending `.cti` check); second lock file in CI |
| Basler docs contradictory on CounterValue; electrical details unknown | §16 bench list before the camera I/O work in Phase 1; drivers read enums at runtime; sync-device F log as primary pulse source |
| Damaged boards from wrong voltage | wizard-enforced line budget and wiring rules; buffered breakout; 3.3 V-only warnings for RP2040/Teensy/ESP32/FLIR Line3 |
| No Mac, FLIR, 2nd camera, Linux PC | §13.3 interim exits; macOS best-effort |
| Licence breach in bundled builds (GPL ffmpeg source, pylon EULA, Qt LGPL) | default builds ship neither gyan ffmpeg nor pypylon; generated `THIRD_PARTY_LICENSES`; CI licence gate; contributor rules in LICENSING.md |
| A wrong or imported camera descriptor corrupts timing or damages hardware | runtime invariants every session; electrical values never guessed; imported sync scope capped at L2; descriptor hash stored per recording (§5.6) |
| Two large releases: problems surface late | fixed internal order (golden suite first); CI and the fault suite run on every commit; the lab keeps v5.4 side by side until Phase 1 passes its exit criteria |

---

## 15. Decisions and resources

**Decided by the owner on 2026-12-02:**

| # | Decision | Outcome |
|---|---|---|
| 1 | GUI toolkit | **Qt (PySide6-Essentials)** (§8.3) |
| 2 | Licence | **BSD-3-Clause**, the most compatible choice that conflicts with no dependency ([LICENSING.md](LICENSING.md), §10.6) |
| 3 | Package name | **open**. The placeholder `camrec` is used until it is chosen; it is kept to a few places so a rename is one search-and-replace |
| 4 | Repository | new repo at `D:\Github_clone\camrec`, hosted on **GitHub**. The v5.4 lab copy stays as it is for current use |
| 5 | DAQ role | **recorder of our signals** only (§1) |
| 6 | Vendors per session | one vendor per session; mixed models of that vendor supported (R11, §5.6) |
| 7 | Camera support | camera model library with a user-facing window (R10, §5.6), covering every area-scan model of both vendors. Exclusions as in decision 9; Mono8-only is temporary until the Phase 2 pixel-format work |
| 8 | FLIR `.cti` check | **deferred**; it gates the FLIR part of Phase 2 only |
| 9 | Camera-type exclusions | **confirmed**: line-scan, embedded BCON/MIPI/GMSL, Camera Link, 3D/ToF (§5.6) |
| 10 | Version | **0.1**, bumped only when the owner asks (§10.5) |
| 11 | Recording duration | free run, or any fixed duration up to 24 h (§7.7) |
| 12 | Roadmap shape | **two phases**, each a large merged development and one release (§13) |

**Still open:**

1. **Package name.**
2. **Python 3.12** as the portable baseline. This is the plan's default and is needed for PySpin; it
   becomes a decision only if a lab PC needs something else.
3. **FLIR route** (when the deferred check is done). Install Spinnaker 4.4 on Ubuntu 24.04 (a VM is
   enough) and on Windows, and record whether a GenTL `.cti` is present, its path and its
   `GENICAM_GENTL64_PATH` registration. If the Linux `.cti` is absent, FLIR on Linux is PySpin-only and §4
   says so.
4. **Tech-transfer sign-off** on the Basler pylon EULA before any public Setup.exe that bundles pypylon.
   The plan's default avoids bundling it, so this is needed only if that default changes (§10.6).
5. **Hardware**:
   - a dual-boot or dedicated Ubuntu PC;
   - a second Basler camera, ideally a different model to exercise mixed-model sessions;
   - a FLIR BFS (borrowed is enough);
   - an RP2040 Pico (and the lab's Arduino Uno);
   - a USB3 PCIe card with several controllers;
   - 74LVC1G17 / 74HCT244 buffers and resistors for the bench.
6. **GitHub repository**: the owner or organisation, and creating it. This is needed for CI in Phase 1.

---

## 16. Bench verification list (in Phase 1, before the camera I/O work, unless noted)

On the a2A2048-114umBAS (repeat on a FLIR BFS when available):

1. `CounterValue` chunk present? `CounterEventSource` enum values? Does a Counter on the trigger line count edges that raised `FrameTriggerMissed`? First `CounterValue` after `CounterReset` (0 or 1)?
2. Does `FrameID` advance on an ignored trigger?
3. `LineStatusAll` sampling instant; inverter behaviour; are output lines visible?
4. GPIO input low-level sink current; GPIO output polarity during `ExposureActive`; internal pull-up rail.
5. Minimum reliable pulse width on Line1 (opto) and Line2/3 (GPIO).
6. Does the pypylon wheel contain Basler's GenTL producer (`.cti`) on Windows/Linux? (Phase 2)
7. USB vendor IDs for the udev rule (Basler 2676, FLIR 1e10). (Phase 1, Linux core)
8. RP2040 PIO capture design: resolution, SM budget, DMA timestamping. (Phase 2)
9. `PYLON_CAMEMU`: chunk and trigger emulation coverage; Mono12/16 support. (Phase 1 / Phase 2 pixel formats)
10. nwbinspector's codec check behaviour on HEVC. (Phase 2, CI)
11. Does the a2A2048-114umBAS expose a `BalanceWhiteAuto` node, and which pypylon does the lab's v5.4 bundle
    actually load? With pypylon >= 26.6 placeholders (confirmed on 26.10), v5.4 refuses a camera without that
    node. If the lab's v5.4 works, the camera must have it. (Phase 1, before Task 7)

---

## Appendix A — Review provenance (rev 1 → rev 2; phase names below are rev 1's and are superseded by the two-phase roadmap in §13)

**Accepted:**

- **All 8 blockers:**
  - triggered-mode loss accounting;
  - recovery depth and session file name;
  - recording lock vs recover;
  - Phase 0 criterion and test seam;
  - the missing Controller phase;
  - CLI console vs gui-script;
  - resources outside the wheel;
  - the portable build after the src move.
- **Most majors.** Folded into §§5–13.

**Rejected or downgraded by the arbiter:**

- **Downgraded to major:**
  - "bit-identical" as a blocker;
  - gui-script as a blocker;
  - wheel resources as a blocker.
- **Rejected for now:**
  - making "disk cannot hold the duration" a warning now. Since rev 4 it applies to fixed durations only; a free run stops cleanly at the disk reserve instead (§7.3, §7.7).
- **Out of v6 scope:**
  - a localhost control API, which also adds attack surface;
  - a Harp build option.
- **Removed from the plan as unverified:**
  - version-specific wheel claims for opencv-headless 5.1 and PySide6 6.12.1 tags. Re-check them when writing the lock files.
- **Kept but marked [BENCH/CI]:**
  - the HEVC nwbinspector claim.
- **Recorded as out of scope rather than corrected:**
  - arenas, i18n, and privacy wording.

**Conflicts and how they were resolved:**

- `pulse_index` source hierarchy (§6.5);
- `session_group.json` naming;
- shutdown: lock strategy plus loss accounting;
- barcode default: Allen/Open Ephys format, with `long-bar` as the fallback;
- the clock-shared mode's ARM timing;
- AVR pack first, RP2040 as the reference;
- disk refusal until rotation exists;
- scope triage;
- the fake driver's phase;
- the ace 2 line budget;
- GPIO sink current.

## Appendix B — Sources

**Repos surveyed:**

- syncrec (VetMedUniViennaMesserli), campy (ksseverson57), dattalab-6-cam/multicamera_acquisition;
- strawlab strand-braid + triggerbox, syntalos, Sun-Lab-NBB ataraxis-video-system;
- ThomasAkam Point_Grey_Bonsai_multi_camera_acquisition, int-brain-lab iblrig, neurojak pySpinCapture;
- DeepLabCut-live-GUI, bonsai-rx pylon/spinnaker/ffmpeg/harp, harp-tech cameracontrollergen2;
- loopbio imgstore, genicam harvesters, AravisProject aravis.

**Vendor documentation:**

- Basler: docs.baslerweb.com (pylon 26.10 release notes, a2A2048-114um feature/I-O pages, AW001260).
- Teledyne FLIR: softwareservices.flir.com/Spinnaker/4.4 and BFS-U3 references; teledynevisionsolutions.com (release notes, TAN2016008, usbfs note).

**Package indexes:** PyPI JSON for pypylon, imageio-ffmpeg, genicam, harvesters, spinnaker-python, rotpy, psutil, jeepney.

**Standards:** PyNWB, neuroconv and DANDI docs; BIDS BEP index; open-ephys sync-barcodes; AllenSDK barcode decoder; pyControl Rsync.

**Our own code:** `basler_ir_recorder.py` line references, as of v5.4.
