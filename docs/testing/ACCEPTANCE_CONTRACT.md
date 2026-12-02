# Acceptance test contract (Phase 1 and Phase 2)

Status: 2026-12-02. The hardware-free acceptance suites in `tests/acceptance/` are written **before**
the code. They are the executable definition of "Phase 1 done" and "Phase 2 done" (plan §13). This page
defines every surface those tests touch, so the implementation knows exactly what to build. If code and
this page disagree, fix one of them in the same commit; never weaken a test to make it pass.

## Running the suites

```
pip install -e ".[dev]"                      # dev extra: pytest, pytest-qt, pytest-timeout, jsonschema, pyserial
pytest tests/acceptance -m phase1            # Phase 1 gate (all must pass at the end of Phase 1)
pytest tests/acceptance -m phase2            # Phase 2 gate
pytest tests/acceptance -m "phase1 and not slow"   # quick loop during development
```

Markers:

| Marker | Meaning |
|---|---|
| `phase1`, `phase2` | which gate the test belongs to |
| `slow` | > 60 s (24 h virtual recording, wheel build, high-speed run) |
| `gui` | needs Qt (`QT_QPA_PLATFORM=offscreen` is set by the conftest) |
| `windows_only`, `linux_only`, `macos_only`, `posix_only` | skipped elsewhere |
| `needs_gentl` | needs a GenTL producer: set `CAMREC_TEST_GENTL_CTI=<path to .cti>` and `CAMREC_TEST_GENTL_SERIAL` |
| `needs_samples` | needs DAQ sample files: set `CAMREC_TEST_SAMPLES=<folder>` |
| `needs_gpu_encoder` | needs a real VAAPI / VideoToolbox encoder; skipped when the probe finds none |

Nothing in either gate needs a camera, a sync board, a DAQ or a GPU. Tests marked `needs_*` are the only
exceptions; they skip with a reason when the resource is absent and are re-run on the bench.

Until the package exists every test fails with `camrec is not built yet` (from the `camrec` fixture). That
is expected: the suites go green task by task.

## 1. Package and CLI

- Import name `camrec`; `camrec.__version__ == "0.1"` (bumped only by the owner, plan §10.5).
- Console script `camrec` and `python -m camrec` are equivalent. GUI script `camrec-gui`.
- `camrec --version` prints `camrec 0.1` and exits 0.
- Importing `camrec`, `camrec.cli`, `camrec.controller` must not import `tkinter`, `PySide6` or `cv2.highgui`
  GUI backends (lazy GUI imports, plan §9.5). `cv2` itself may be imported (headless build).

| Command | Contract |
|---|---|
| `camrec self-check [--json] [--cameras N]` | exit 0 when no check is `fail`; `--json` prints `{"checks": [{"name", "state": "ok\|warn\|fail", "detail"}], "services": {name: {"state": "ok\|degraded\|unavailable", "reason"}}}` |
| `camrec record --profile P.toml --output DIR` | headless; returns when every recording in the profile has finished (fixed duration) or after SIGINT/SIGTERM (free run); exit 0 when all recordings were joined and verified; prints one JSON line per finished recording when `--json` is given: `{"path": ..., "stop_reason": ...}` |
| `camrec recover DIR [--mixed cpu\|keep\|ask]` | finds pending RAW and unjoined recordings recursively (depth ≤ 3); never touches a folder whose `.recording_active` lock is held |
| `camrec check PATH [--json]` | PATH = one recording, a session or a folder of them; exit 0 only when every verdict is `pass`; `--json`: `{"recordings": [{"path", "verdicts": {"COMPLETE": v, "TIMING": v, "SYNCED": v}}]}` with v ∈ `pass\|fail\|not_countable\|not_applicable` |
| `camrec timing-report PATH` | writes `timing_report.txt` + `timing_report.json` as in v5.4 |
| `camrec settings --list [--json]` | one entry per schema setting: `{"name","type","unit","default","min","max","scope","advanced","help"}` |
| `camrec models list\|show ID\|validate FILE\|probe SERIAL\|qualify SERIAL --scope record\|sync [--sync-device URL]\|export ID FILE\|import FILE` | `--json` on list/show/validate/probe/qualify; validate exits non-zero on errors |
| `camrec doctor linux --dry-run` | prints the exact sudo commands it would need, executes nothing, exit 0 |
| `camrec flash --pack NAME --port URL` | verifies `firmware_sha256` before flashing; refuses on mismatch (exit ≠ 0) |
| legacy `--self-check`, `--recover DIR [--mixed ...]`, `--timing-report DIR`, `--bench FILE` | aliases of the subcommands; print one deprecation line to stderr |

### Profile files (TOML)

```toml
schema_version = 1
[session]
vendor = "basler"
codec = "FFV1"            # FFV1 | H264 | H265
encoder = "cpu"           # cpu | auto | fakegpu
chunk_minutes = 5

[[camera]]
serial = "FAKE0001"
subject_id = "m1"
duration = "00:00:05"     # "HH:MM:SS" from 00:00:01 to 24:00:00, or "free"; default "05:00:00"
clock = "free-run"        # free-run | external
rotate_every = "off"      # "off" | "<hours>h" | "at HH:MM"

[[group]]                 # optional synced group; member cameras must also appear in [[camera]]
cameras = ["FAKE0001", "FAKE0002"]
clock = "sync-device"     # sync-device | external
sync_device = "sim://..."
rate_hz = 30.0
duration = "00:00:05"
```

Validation errors (unknown key, duration > 24:00:00, empty subject_id, mixed vendors) make
`camrec record` exit with code 2 and a message naming the key, before any camera is opened.

## 2. Fake rig (hardware-free cameras, clocks and faults)

`camrec.testing` is part of the shipped package (it is also how `self-check` tests itself without hardware).

```python
from camrec.testing import FakeRig, FakeCameraSpec, FaultPlan, SimulatedSyncDevice

rig = FakeRig(
    cameras=[FakeCameraSpec(vendor="basler", model="a2A2048-114umBAS", serial="FAKE0001",
                            width=64, height=48, fps=30.0, pixel_format="Mono8",
                            tick_hz=1e9, clock_ppm=0.0, firmware="1.0",
                            scan_type="areascan", interface="usb3")],
    clock="virtual",            # "virtual": frames are produced as fast as the pipeline accepts, camera
                                # timestamps advance at the nominal rate; "real": wall-clock paced
    faults={"FAKE0001": FaultPlan(drop_frame_ids=[10, 11], disconnect_after_frames=None,
                                  reconnect_after_s=None, missed_triggers=[],
                                  host_stall_s_at_frame=None, gpu_fail_on_chunk=None,
                                  crash_after_frames=None)},
    disk_free_bytes=None,       # None = real free space; int, or list of ints consumed one per check
    fake_gpu=False,             # True: the encoder registry offers "fakegpu" (libx264 underneath, reported as GPU)
    external_pulses=None,       # e.g. {"rate_hz": 30, "pauses": [(5.0, 10.0)], "missing": [100, 101]}
    machine=None,               # MachineProfile override for the capacity planner (see §6)
    workdir=tmp_path)
rig.env                          # dict: environment for subprocesses (contains CAMREC_FAKE_RIG=<rig.json>)
rig.inject("FAKE0001", "disconnect", for_s=2.0)   # runtime fault, also while a recording runs
rig.set_disk_free(50_000_000)
```

- The `fake` driver is selected automatically when `CAMREC_FAKE_RIG` is set; real SDKs are not loaded.
- Fake cameras expose the same capabilities a descriptor needs: chunks (Timestamp, FrameID, ExposureTime,
  Gain, CRC, LineStatusAll, CounterValue), lines Line1–Line3, trigger/counter/event nodes, and a node map for
  the model-library probe. `FakeCameraSpec(nodes={...})` overrides or removes nodes (e.g. to fake a model
  without `CounterValue`).
- `SimulatedSyncDevice(board="avr"|"rp2040", rig=rig, caps=None, faults=None)` speaks SyncLink v1. Its
  `.url` (`sim://<id>`) is accepted wherever a serial port is. It drives the trigger input of the rig's
  cameras it is wired to (`dev.wire(serial, trigger_line="Line2", exposure_line="Line3")`) and timestamps
  their exposure-out. `faults`: `{"drop_lines": [seq...], "reset_at_pulse": n, "host_silence_s": x}`.
- `camrec.testing.legacy.run_v54(rig, seconds, output_dir, codec="FFV1") -> Path` runs the repo's
  `basler_ir_recorder.py` (v5.4) against `fakepylon` and returns its recording folder. Used for golden
  equivalence and to create v5.4 crash fixtures (`crash_after_frames`).

## 3. Controller API (in-process scenarios)

```python
from camrec.controller import Controller
ctl = Controller(output_dir=tmp_path, env=rig.env)          # env optional (defaults to os.environ)
sess = ctl.open_session(vendor="basler")                     # raises VendorMismatch for other vendors' cameras
cam = sess.add_camera("FAKE0001", subject_id="m1")           # raises SubjectRequired if subject_id is empty
cam.configure(duration="00:00:05" | None, clock="free-run" | "external", codec="FFV1" | "H264" | "H265",
              encoder="cpu" | "fakegpu" | "auto", roles={"trigger_in": "Line2"})
cam.start(); cam.stop(); res = cam.wait_finished(timeout=60)  # -> RecordingResult(path, summary, stop_reason)
grp = sess.create_group(["FAKE0001", "FAKE0002"], clock="sync-device", sync_device=dev.url, rate_hz=30.0)
grp.start(duration="00:00:05"); results = grp.wait_finished(timeout=120)   # list[RecordingResult]
sess.decisions                                               # non-modal decision queue (list of Decision)
sess.close(); ctl.close()
```

Exceptions live in `camrec.errors`: `VendorMismatch`, `SubjectRequired`, `DurationTooLong`, `ExcludedCamera`,
`ProfileError`, `RefusedByPreflight` (carries `.verdicts`).

## 4. Recording outputs

Per camera recording folder `<subject>_<camera>_<YYYYmmdd_HHMMSS>/` inside `<output>/<session>/`:

| File | Required content |
|---|---|
| `session.json` | `schema_version`, `app_version`, camera, descriptor, settings, duration, clock mode, encoder binding (`encoder`, `preset`, `crf`, `ffmpeg_version`) |
| `<rec>_metadata.csv` | v5.4 columns (`session_frame_index`, `chunk`, `encoder`, `encoder_quality`, `decoded_md5`, `frame_id`, `block_id`, `camera_timestamp_ticks`, `frame_time_ns`, `frame_time_utc`, `host_latency_us`, `exposure_us`, `gain_db`, `crc_ok`, `segment`, `raw_md5`) plus `pulse_index`, `line_status` |
| `<rec>.mp4` / `<rec>.mkv` | joined video, one per camera |
| `recording_summary.json` | see below |
| `events.csv`, `events.jsonl` | `events.jsonl`: one object per line with `time_unix_nano`, `severity_text`, `body`, `attributes.event` |
| `timing_report.json` | as v5.4 |
| `camera_model.resolved.toml` | resolved descriptor used for this recording |

`recording_summary.json` keys (all required): `schema_version`, `app_version`, `camera {vendor, model, serial}`,
`descriptor {id, revision, content_hash, level_record, level_sync}`, `duration {mode: "fixed"|"free", seconds}`,
`stop_reason` (`duration_reached|user|disk_reserve|shutdown|camera_lost|error`), `frames {recorded,
missing, lost_by_cause {missed_trigger, transport, host, camera, shutdown, disk_full}}`, `timing {nominal_fps,
measured_fps, cfr_ok}`, `audits {ran: [...], not_run: {name: reason}}`, `joined {path, verified, mixed_encoders}`,
`encoder {name, preset, crf, ffmpeg_version}`, `ram_pool {bytes, lock: "locked"|"partial"|"unlocked"}`.

Session folder: `session_group.json` (never `session.json`), `events.jsonl`, `sync_events.csv` when a sync device
was used. JSON Schemas for every file ship in `camrec/resources/schemas/` and `camrec check` validates them.

## 5. Sync

- `camrec.sync.synclink`: `crc8(payload: bytes) -> int`, `encode(seq: int, kind: str, *fields) -> bytes`,
  `parse(line: bytes) -> Message(seq, kind, fields)` raising `FramingError` on bad CRC/format.
- Host behaviour required by the tests: refuses `protocol_major` mismatch; detects `seq` gaps (logged as
  `sync_log_gap`); handles a second `HELLO` mid-run as `SYNC_DEVICE_RESET`; replays after reconnect.

## 6. Camera model library and capacity planner

- `camrec.models`: `builtin_ids() -> list[str]`, `load(path_or_id) -> Descriptor`, `validate(path) -> list[Issue]`
  (`Issue.severity in {"error","warning"}`, `Issue.key`), `Library(paths=[...]).match(device_info) -> Match`
  (`.descriptor`, `.score`, `.explain() -> str`; raises `AmbiguousMatch` on exact ties),
  `probe(serial, env, active=False) -> ProbeResult` (`.fields`, `.conflicts`), `qualify(serial, scope, env, sync_device=None)
  -> QualificationResult` (`.level`, `.tests {id: "pass"|"fail"|"n/a"}`).
- Built-in id `basler/a2A2048-114umBAS` exists from Phase 1.
- `camrec.capacity.plan(cameras, output_dir, duration, codec, machine=None) -> CapacityPlan` with `.verdicts`
  (each `resource`, `level in {"ok","warn","red"}`, `refuse: bool`, `message`) and `.refused: bool`.
  `camrec.capacity.MachineProfile(cores, ram_available_bytes, disk_write_bytes_s, disk_free_bytes,
  usb_controllers={controller_id: [serials]}, encoder_fps={...}, verify_fps={...}, gpu_sessions=0)`.

## 7. Platform services

`camrec.platform.services() -> dict[str, ServiceStatus]` with `state in {"ok","degraded","unavailable"}` and a
non-empty `reason` when not ok. Required keys: `keep_awake, shutdown_hold, priority, child_lifetime,
pause_encoder, lock_ram, available_ram, preallocate, durable_write, filesystem_check, os_drive_reserve,
single_instance, restart_pending, power, gpu_names, usb_topology, camera_access`.

## 8. GUI (Qt)

`camrec.ui.app.create_main_window(controller) -> QMainWindow`. Widgets carry `objectName`s used by tests:
`recordView`, `cameraTile:<serial>`, `subjectId:<serial>`, `recordButton:<serial>`, `durationMode:<serial>`
(`QComboBox`: "Free run", "Fixed duration"), `durationValue:<serial>` (`QTimeEdit`/spin; max 24:00:00),
`decisionQueue`, `modelLibraryWindow` (opened by the action `actionModelLibrary`), `diagnosticsView` (Phase 2).
No modal dialog may open for non-blocking decisions (tests fail if `QApplication.activeModalWidget()` is set).

## 9. Additional surfaces used by the tests

Collected from the test files; each is part of the contract.

**Paths and settings**
- `camrec.paths.settings_file()`, `camrec.paths.log_dir()`: platformdirs locations; `CAMREC_CONFIG_DIR` overrides
  the config folder (tests), `CAMREC_PORTABLE=1` (or a `portable.txt` marker) keeps them next to the install.
- `camrec.settings.profiles.load_profile(path) -> Profile`; `Profile.cameras[i].duration` is a `timedelta` or
  `None` (free run).
- `camrec.settings.legacy.import_v54_settings(path) -> ImportResult` (`.duration`); copies, never moves, and
  records `migrated_from` in the new settings file.
- Setting names in `camrec settings --list` include at least: `duration` (default `05:00:00`, max `24:00:00`),
  `h265_crf`, `h264_crf`, `gop_frames`, `chunk_minutes`, `fsync_interval_s`, `min_frame_psnr_db`,
  `max_mean_bias`, `pylon_buffer_bytes`, `no_frame_stall_s`.

**Controller and session**
- `Session.available_cameras() -> list[AvailableCamera(serial, vendor, model, selectable, reason)]`.
- `Session.camera(serial)`, `Session.preflight() -> CapacityPlan`, `Session.accept_warnings(plan)` (logged in
  `session_group.json["capacity"] = {"overridden": bool, "verdicts": [...]}`).
- `Session.decisions[i].answer(choice)`; one decision per session-wide question.
- `Session.share_clock(serials, sync_device, rate_hz)` (Phase 2, clock-shared mode).
- `CameraHandle.configure(..., pixel_format=, chunk_seconds=, start_stop_in={"device","input","mode"},
  device_ttl_inputs={name: input}, schedule={"start_at","stop_at","repeat"})`.
- `CameraHandle.start(wait_for_trigger_s=None, start_anyway=False)`, `.arm()`, `.descriptor_level(scope)`.
- `Group.compatibility() -> list[Row(serial, checks)]`; `Session.create_group(..., clock="camera-primary",
  primary=serial, illum_out={...}, barcode={"format","output"})`.
- `Controller.post_decision(kind, text, default)`, `Controller.configure_alerts(webhook=, min_severity=)`.
- Summary extras: `frames.armed_discarded`; `stop_reason` also `ttl`, `schedule`; Phase 2 adds `pixel {pfnc,
  significant_bits}`, `verification {psnr_peak}`, `audits.closed_loop {pulses_sent, losses}`,
  `schedule {missed_start}`; metadata column `illum_state`.
- `session.json["encoder_binding"] = {encoder, preset, crf, ffmpeg_version}`.
- Event names: `recording_started`, `recording_stopped`, `chunk_verified`, `joined`, `stop_requested`,
  `camera_lost`, `SYNC_DEVICE_RESET`, `sync_log_gap`, `sync_replayed`. Audit names include
  `camera_trigger_counter`, `counter_value_chunk`.
- Schema files: `resources/schemas/{recording_summary,session,session_group}.schema.json`.

**Fake rig extras**
- `FakeCameraSpec(..., nodes=None, multipart=False)`; `FaultPlan(..., ffmpeg_version_change_on_chunk=None)`.
- `FakeRig.start_external_pulses(rate_hz)`, `.schedule_line_toggles(serial, line, at_frames)`,
  `.schedule_fault(serial, kind, at_pulse, count)` with kind in `wire_cut|overtrigger|usb_drop|host_stall`,
  `.wire_primary(primary, output_line, secondaries)`, `.advance_virtual_time(s)`, `.set_wall_clock(iso)`.
- `camrec.testing.legacy` is importable as `camrec.testing.legacy` and as attribute `testing.legacy`.
- `camrec.testing.simulated_daq_file(device, path, rate_hz, offset_s, drift_ppm, channels) -> Path`.
- `SimulatedSyncDevice`: `.wire(serial, trigger_line, exposure_line, ttl_line=None)`, `.total_pulses`,
  `.host_commands` (objects with `.kind`), `.pulses_before_all_cameras_armed`, `.set_input(n, level)`,
  `.schedule_input_edges(n, at_s)`, `.hello_caps` (dict).

**Sync**: `crc8` is CRC-8/SMBUS (poly 0x07, init 0x00, no reflection, xorout 0x00; check value 0xF4).
`camrec flash --pack NAME --port URL [--firmware FILE]`.

**Models**: `models.builtin_path(id)`, `models.dump(dict, path)`, `Descriptor.to_dict()`, `.match`, `.sensor`,
`.timing`, `.abstract`; `models.DeviceInfo(vendor, model, firmware, interface, serial)`; `Match.level_record`;
`ProbeResult.fields` uses dotted keys incl. `sensor.width_px`, `metadata.chunk_selectors`, `io.line_names`;
`qualify(..., roles=[...]) -> QualificationResult(.roles)`; `models.UserLibrary(dir)` with `add_from_probe`,
`set_qualification`, `edit`, `get(id).qualification`.

**Platform and core**: `camrec.platform.acquire_instance_lock(path) -> Lock|None` (`.release()`);
`camrec.core.encode_service.job_key(path)`; `camrec.core.pixels.pack/unpack`; `camrec.core.ffmpeg.detect()`
(`.version_tuple`); `camrec.core.encoders.registered()`, `.probe(name)` (`.state in verified|failed|absent`).

**Phase 2 tools**: `camrec.drivers.genicam.allowed_producer(producer_vendor, camera_vendor)`;
`camrec.sync.barcodes.encoder(fmt, seed).edges/value_at`, `decode(fmt, edges)`;
`camrec.align.importers.<name>.read_digital(path)`; `camrec align`, `camrec export-nwb [--timebase] [--archive]
--out`, `camrec offload SRC DEST [--delete-source]`, `camrec doctor flir|macos`;
`camrec.export.neuroconv.RecorderVideoInterface`; `camrec.tools.licence_gate.scan/scan_lockfile`;
`camrec.tools.first_run.ffmpeg_plan()`; `packaging/linux/build_tarball.sh --out --public`;
`build_portable.ps1 -Public`; lock files in `requirements-lock/`.

**GUI extras**: widget properties `maximumSeconds`, `defaultSeconds` on `durationValue:*`; `modelIds` on the
library window; `count` on `decisionQueue`; `window.controller`; Phase 2 widgets `gauge:<name>` inside
`diagnosticsView`, buttons `testPulses*`, `testTtlInputs*`, `testExposureFeedback*`, `testSecondaryFollows*`,
labels `stateChip:*`.
