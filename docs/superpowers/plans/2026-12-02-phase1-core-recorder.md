# Phase 1 — Core recorder: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build Phase 1 of camrec (plan §13.1) so that the whole hardware-free acceptance gate
`pytest tests/acceptance -m phase1` passes, then run the hardware soaks.

**Architecture:** The v5.4 single file is carved into the `camrec` package behind a Controller API
(docs/UPGRADE_PLAN.md §5). Vendor frontends (`drivers/`) feed a vendor-free backend (`core/`); a fake driver
and `camrec.testing` make every guarantee testable without hardware. The Qt GUI and the headless CLI are both
clients of the Controller.

**Tech Stack:** Python 3.12, pypylon, numpy, opencv-python-headless, imageio-ffmpeg (ffmpeg as a subprocess),
PySide6-Essentials, platformdirs, tomlkit/tomllib, jsonschema, pyserial, pytest + pytest-qt, uv, hatchling.

**How this plan is written (deviation from the default plan format, on purpose):** Phase 1 is ~48–59
person-weeks, far too large to write every line of implementation into a plan. The **acceptance suite
(`tests/acceptance/phase1/`) and the contract (`docs/testing/ACCEPTANCE_CONTRACT.md`) are the exact spec**.
Each task below lists the acceptance tests it must turn green, the unit tests to write first, the files it
owns, and its done criteria. Work TDD inside each task: unit test → red → implement → green → commit.

**Environment:** always `.venv` (docs/DEVELOPMENT.md). Commands below use `py` for
`.venv\Scripts\python.exe` (Windows) / `.venv/bin/python`.

**Ground rules for every task**
- Never edit an acceptance test to make it pass. If the contract is wrong, change contract + test together in
  a separate commit that says why.
- Never change the version (`0.1`) — only the owner bumps it.
- Never weaken a v5.4 guarantee (plan §0); when in doubt, add a fault-suite case.
- Commit after every green step. Push at the end of each task; CI must stay green for unit tests.

---

## File structure (target for Phase 1)

```
pyproject.toml                       T1   hatchling, version from src/camrec/__init__.py, extras, scripts
basler_ir_recorder.py                T1   becomes the 3-line shim to camrec.cli:main; the v5.4 code is first
                                          copied verbatim to src/camrec/testing/legacy/v54.py (T2 step 1)
src/camrec/__init__.py               T1   __version__ = "0.1"
src/camrec/__main__.py, cli.py       T1   argparse subcommands + legacy aliases
src/camrec/paths.py                  T1   platformdirs, CAMREC_CONFIG_DIR, portable marker
src/camrec/errors.py                 T1   VendorMismatch, SubjectRequired, DurationTooLong, ExcludedCamera,
                                          ProfileError, RefusedByPreflight
src/camrec/core/                     T4   pool, raw_writer, encode_service, verify, join, timing, ffmpeg,
                                          encoders, events, schemas, recovery
src/camrec/settings/                 T5   schema.py, profiles.py, legacy.py
src/camrec/controller/               T6   controller.py, session.py, camera_session.py, group.py, decisions.py
src/camrec/drivers/                  T7   base.py (CameraDriver/CameraHandle/Frame/FrameMeta), basler.py, fake.py
src/camrec/models/                   T8   schema.py, library.py, match.py, probe.py, qualify.py, dialects/
src/camrec/capacity.py               T11
src/camrec/io_roles.py               T12  line roles, budget, pulse_index accounting helpers
src/camrec/sync/                     T13  synclink.py, host.py, packs/synclink-avr/ (manifest, firmware src+hex)
src/camrec/platform/                 T14  base.py, windows.py, linux.py, macos.py (stubs report unavailable)
src/camrec/ui/                       T15  app.py, record_view.py, setup_view.py, advanced.py, model_library.py
src/camrec/testing/                  T2/T3 fake rig, fakepylon, legacy runner, simulated sync device
src/camrec/resources/                T4/T8/T13/T14 schemas/, camera_models/, firmware/, udev/, desktop/
packaging/windows/                   T16  build_portable.ps1, install.ps1, … (moved from repo root/portable)
tests/unit/                          all  per-module unit tests
tests/acceptance/                    done the gates (already written)
.github/workflows/ci.yml             T1   unit tests blocking; acceptance phase1 non-blocking until T17
```

---

### Task 1: Package skeleton, CLI, CI

**Files:** Create `pyproject.toml`, `src/camrec/{__init__,__main__,cli,paths,errors}.py`,
`.github/workflows/ci.yml`, `tests/unit/test_cli.py`. Modify `basler_ir_recorder.py` → shim (after T2 has
copied v5.4 into `src/camrec/testing/legacy/v54.py`; do T2 step 1 first).

**Turns green:** `test_p1_packaging.py::{test_version_is_0_1, test_cli_version, test_pyproject_metadata,
test_core_imports_are_gui_free, test_shim_runs_new_cli, test_settings_and_logs_go_to_user_dirs}`.

- [x] **Step 1: Unit tests first** in `tests/unit/test_cli.py`: `--version` output; unknown subcommand exits 2;
  each legacy flag maps to its subcommand and writes "deprecated" to stderr; `paths.settings_file()` honours
  `CAMREC_CONFIG_DIR` and `CAMREC_PORTABLE`.
- [x] **Step 2: Run** `py -m pytest tests/unit/test_cli.py -q` → FAIL (no package).
- [x] **Step 3: Implement** `pyproject.toml`:
  `[project] name="camrec"`, `dynamic=["version"]`, `requires-python=">=3.10"`, `license="BSD-3-Clause"`,
  `license-files=["LICENSE"]`, deps (numpy>=1.26,<3; opencv-python-headless>=4.11,<6; imageio-ffmpeg; platformdirs;
  psutil; tomlkit; tomli; jsonschema; pyserial), extras `basler=["pypylon"]`, `gui=["PySide6-Essentials"]`,
  `linux=["jeepney>=0.8"]`, `dev=[pytest, pytest-qt, pytest-timeout, ruff, build]`;
  `[project.scripts] camrec="camrec.cli:main"`; `[project.gui-scripts] camrec-gui="camrec.ui.app:main"`;
  `[tool.hatch.version] path="src/camrec/__init__.py"`; build backend `hatchling>=1.27`.
  CLI with subcommand stubs that exit 3 ("not implemented") so later tasks fill them in.
- [x] **Step 4: Run** unit tests + the listed acceptance tests → PASS.
- [x] **Step 5: CI** `.github/workflows/ci.yml`: matrix windows-latest / ubuntu-24.04, Python 3.12, `uv venv`,
  `uv pip install -e ".[dev,gui,basler]"`, `pytest tests/unit` (blocking),
  `pytest tests/acceptance -m "phase1 and not slow"` with `continue-on-error: true` until T17.
- [x] **Step 6: Commit + push**: `feat: package skeleton, CLI and CI`.

**Status:** done 2026-12-02 (commit 8e3db8c, CI green on Windows + Ubuntu). `test_core_imports_are_gui_free[camrec.controller]` turns green with Task 6.

**Done when:** `uv pip install -e .` works on Windows and Linux CI; listed tests green.

### Task 2: Characterisation harness (v5.4 under test)

**Files:** Create `src/camrec/testing/legacy/{__init__,v54}.py` (v5.4 copied verbatim),
`src/camrec/testing/fakepylon/` (the pypylon surface v5.4 uses: TlFactory, InstantCamera, GrabResult with chunk
attributes, ConfigurationEventHandler, PlaceholderParameter behaviour), `tests/unit/test_fakepylon.py`.

**Turns green (together with T3–T6):** `test_golden_equivalence_with_v54`, `test_v54_recording_folders_still_readable`,
`test_v54_crash_folder_is_recovered`.

- [x] **Step 1:** `git mv`-free copy: `src/camrec/testing/legacy/v54.py` = byte-identical copy of the root
  `basler_ir_recorder.py` (assert with a unit test comparing SHA-256 against commit 148cdf6's blob).
- [x] **Step 2: Unit tests** for fakepylon: deterministic frames from a seed; ChunkFrameID/ChunkTimestamp
  advance per frame; missing node returns a PlaceholderParameter (pypylon ≥ 26.6 behaviour); `IsAvailable()`.
- [x] **Step 3:** `run_v54(rig, seconds, output_dir, codec)`: inject fakepylon via `sys.modules["pypylon"]`, drive
  `CameraWorker` + `ChunkEncoder` headless (no Tk root: patch the Tk-bound callbacks), honour `crash_after_frames`
  by killing the child process. Inject a frozen clock and `-threads 1` for determinism.
- [x] **Step 4:** Freeze golden outputs from v5.4 in `tests/unit/golden/` (RAW MD5s, frame_id/ts columns, FFV1
  decoded MD5s) and a volatile-field list (plan §12.1).
- [x] **Step 5: Commit + push**: `test: v5.4 characterisation harness with fakepylon`.

**Status:** done 2026-12-03. Findings recorded for later tasks:
- **pypylon >= 26.6 placeholders (confirmed on pypylon 26.10 + Basler's emulator):** a missing node returns
  `PlaceholderParameter`; nodes have `IsReadable/IsWritable/IsValid` (no `IsAvailable`); a missing chunk raises
  `AttributeError`. v5.4 then refuses any camera without `BalanceWhiteAuto` ("BalanceWhiteAuto = ?"); pinned by
  `test_v54_refuses_placeholder_nodes`. The run_v54 harness models the pre-26.6 raising behaviour, which matches
  v5.4 working in the lab. Bench item added (plan §16 item 11). Task 7's Basler driver must use `IsValid()`.
- **ffmpeg 9 (imageio-ffmpeg 0.8.2) breaks v5.4's join:** the joined MKV's timestamps come back in µs where v5.4
  expects ms ("frame times are not on the 1/fps grid"). Phase 1 pins imageio-ffmpeg `>=0.6,<0.7` (ffmpeg 7.1);
  the bump is Phase 2 Task 4 and must fix the PTS check.
- **pylon 26.08.1 SDK is installed on the dev PC** (`C:\Program Files\Basler\pylon`, `ProducerU3V.cti` on
  `GENICAM_GENTL64_PATH`): usable for Phase 2 Task 1's GenTL test and for `PYLON_CAMEMU` runs.

### Task 3: Fake rig and fake driver

**Files:** `src/camrec/testing/{__init__,rig,specs,faults,virtual_clock,fake_gpu}.py`,
`src/camrec/drivers/fake.py`, `tests/unit/test_fake_rig.py`.

**Turns green (with T6):** every acceptance test that only needs recordings from fake cameras.

- [x] **Step 1: Unit tests:** rig.json round trip; `rig.env` contains `CAMREC_FAKE_RIG`; virtual clock advances
  camera ticks at nominal fps independent of wall time; `clock_ppm` scales ticks; each `FaultPlan` field
  produces the documented effect at the documented frame; `set_disk_free` consumed by the disk probe;
  `inject(...)` works while streaming; `fake_gpu` encoder registered only when enabled.
- [x] **Step 2:** Implement; the fake driver implements the full CameraHandle contract (T7 defines it — write T7
  Step 1 interface first, then this).
- [x] **Step 3: Commit + push**: `feat(testing): fake rig, faults and virtual clock`.

**Status:** done 2026-12-03.
- `camrec.drivers.base`: the CameraDriver/CameraHandle contract (plan §5.2) with Frame release semantics,
  segments, `tick_reset`, `None` for unsupported fields; written here because the fake driver implements it.
- `camrec.testing.device`: one fake camera shared by `fakepylon` and the fake driver (faults: drops, host stall
  that overflows the camera buffer keeping the oldest frames, disconnect/reconnect with counter restart).
- `camrec.testing.rig.FakeRig` (rig.json, `CAMREC_FAKE_RIG`, cross-process control channel, disk-free override),
  `camrec.core.disk` (every free-space read goes through it), `camrec.testing.fake_gpu`.
- `camrec.drivers.fake` + `camrec.drivers.get_driver()` (fake when a rig is set; native drivers from Task 7).
- Acceptance harness: recovery tests now fail fast when the recorder exits (Phase 1 run: ~16 s instead of minutes).

### Task 4: Core extraction (pipeline out of the single file)

**Files:** `src/camrec/core/{pool,raw_writer,encode_service,verify,join,timing,ffmpeg,encoders,events,schemas,recovery}.py`,
`src/camrec/resources/schemas/*.schema.json`, `tests/unit/core/…`.

**Turns green (with T6):** `test_recording_folder_contract`, `test_outputs_validate_against_shipped_schemas`,
`test_events_jsonl_structure`, `test_check_*`, `test_timing_report`, `test_camera_clock_drift_corrected`,
`test_path_keys_respect_case_sensitivity`.

- [x] **Step 1:** Move code function-by-function from v5.4 with its unit tests; after each move re-run the
  T2 golden suite (must stay identical).
- [x] **Step 2:** Add `schema_version` to every JSON written; legacy adapter reads files without it as `0.x`.
- [x] **Step 3:** `events.jsonl` writer (keys per contract §4) next to `events.csv`.
- [x] **Step 4:** ffmpeg latent fixes (plan §9.4): version-aware `-fps_mode`, `-nostdin` everywhere,
  `_find_exe` checks `os.X_OK`; job keys use `os.path.normcase`.
- [x] **Step 5:** triggered-mode accounting hooks (`pulse_index`, causes) — data model only; logic in T12.
- [x] **Step 6: Commit + push** per module.

**Status:** done 2026-12-03.
- Step 1 (commit 2b1ac0a): 16 `camrec.core` modules + `camrec.platform.compat`, split verbatim from v5.4 by an AST
  script (no unresolved names, no import cycles). Proof: `run_v54(core=True)` runs v5.4's own CameraWorker on the
  extracted modules (150+ names routed) and reproduces the frozen golden output and drop accounting exactly.
- Step 2: `camrec.core.schemas` (`schema_version` "1.0", v5.4 files read as "0.x", newer majors refused) and the three
  shipped JSON Schemas; summaries, chunk info and timing reports are stamped; `events.jsonl` (OpenTelemetry log keys)
  next to `events.csv`; `pulse_index` and `line_status` columns appended to the metadata CSV; `fps_mode_args()` used
  by the GPU probe; `_find_exe` requires an executable file; `job_key()` uses `os.path.normcase` instead of `.lower()`;
  `camrec.core.ffmpeg.detect()`.
- Deferred on purpose: v5.4's `session.json` is still written by v5.4's CameraWorker in the golden harness; the new
  session/summary format (descriptor, duration, frames.lost_by_cause, ...) is produced by the Controller in Task 6.

### Task 5: Settings schema, profiles, v5.4 import

**Files:** `src/camrec/settings/{schema,profiles,legacy}.py`, `tests/unit/settings/…`.

**Turns green:** `test_settings_list_is_generated_from_schema`, `test_invalid_durations_refused_before_opening_cameras`
(validation half), `test_valid_durations_accepted_by_validator`, `test_default_duration_is_five_hours`,
`test_v54_settings_import`.

- [x] Unit tests for every validation rule in contract §1 "Profile files" (exit code 2, key named in message).
- [x] Schema entries for all ~60 v5.4 tunables with type/unit/range/default/help/scope/advanced.
- [x] `camrec settings --list [--json]`. Commit + push.

**Status:** done 2026-12-03. 51 unit tests in `tests/unit/settings/`; the 5 acceptance tests above are green (11
passes in that file; the other 7 need the Controller and real recording, Task 6).
- `camrec.settings.schema`: 49 settings, defaults taken from `camrec.core.config`. Every tunable constant there is
  covered; the rest of the "~60" were file names, sensor geometry and the camera model, which are not settings.
  `parse_duration`: `free` or `00:00:01`..`24:00:00`.
- `camrec.settings.profiles`: strict TOML loader/saver (round-trips); errors name the key (`camera[0].duration`,
  `group[0].sync_device`, `session.mystery`, ...).
- `camrec.settings.store`: `settings.json` stores only non-defaults; `set(..., pin=True)` keeps an explicit choice.
- `camrec.settings.legacy.import_v54_settings`: v5.4 file never changed (a copy is kept as
  `v5.4_recorder_settings.json`); imported values are pinned; `00:00:00` = free run; >24 h = free run + warning;
  unknown keys kept under `unmapped`.
- `errors.DurationTooLong` is now a subclass of `ProfileError` (a too-long duration is a profile error naming its key).
- `camrec record` validates the profile before creating anything (exit 2 with the key on stderr); a valid profile
  still exits 3 until Task 6.

### Task 6: Controller, headless record, recover, check, recording lock

**Files:** `src/camrec/controller/{controller,session,camera_session,group,decisions,results}.py`,
CLI wiring for `record`, `recover`, `check`, `timing-report`, `self-check` (basic), `tests/unit/controller/…`.

**Turns green:** `test_headless_record_profile_end_to_end`, `test_power_cut_then_recover_finds_everything`,
`test_recover_never_touches_a_live_recording`, `test_second_headless_instance_cannot_steal_a_camera`,
`test_subject_id_required`, `test_session_group_file_and_recursive_layout`, plus everything from T4 that needed
a running recorder.

- [x] Move session lifecycle, encoder ownership, recovery scan and the mixed-encoder decision policy out of v5.4
  `App` into the Controller; decision queue is non-modal (`Session.decisions`).
- [x] `.recording_active` held under an OS lock for the whole recording; every recovery path tries a
  non-blocking lock first (plan §7.4).
- [x] Recursive discovery (depth ≤ 3), `session_group.json`. Commit + push.

**Status:** done 2026-12-03.
- `camrec.controller`: `Controller` (drivers, one shared `EncodeService`, mixed-encoder question routed to
  `Session.decisions`, default CPU after `MIXED_ASK_TIMEOUT_S`), `Session` (vendor lock, exclusions,
  `available_cameras`, lazy session folder, `session_group.json`, session `events.jsonl`), `CameraSession`
  (= contract `CameraHandle`) and `Recording`: v5.4's CameraWorker acquisition loop moved behind the driver
  contract (FrameID/BlockID loss accounting, grab failures, fixed-parameter check, reconnect into a new segment
  with the outage counted as transport loss). Fixed durations stop on the exact frame by camera time (host-clock
  backup 2 s later); free runs stop cleanly at the disk reserve. `results.finalize_summary` writes the contract
  summary after the join (also for recordings recovered after a crash: stop_reason `error`, losses counted as
  transport with the cause marked unknown). `recovery`: discovery, live/stale marker handling, `recover()`.
- `camrec.platform.acquire_instance_lock` (msvcrt / flock): `.recording_active` is locked for the whole recording
  (released by the writer just before it removes the marker); a per-camera lock in `%TEMP%/camrec-locks` makes a
  second camrec fail with "camera ... is in use".
- CLI: `record` (SIGINT = user stop, SIGTERM/SIGBREAK = shutdown, `--json` lines), `recover`, `check`
  (COMPLETE/TIMING/SYNCED, schema validation, v5.4 folders), `timing-report` (recursive), `self-check` (basic:
  Python, ffmpeg FFV1 round trip, cameras, RAM, disk; services from Task 14).
- Core hooks (golden-neutral): `RecordingSession.active_lock` and `.summary_extra`.
- Fake rig fixed to match the acceptance spec (separate commit edc6b56): `clock_ppm` is a frame-clock error
  (measured rate fps·(1+ppm)), and timestamps are exact per frame (were rounded per period: 100 ns short after
  10 s). Golden re-frozen; only `camera_timestamp_ticks` changed.
- Deferred on purpose: `[[group]]` profiles and `create_group` say "Tasks 12-13"; `preflight` raises until Task 11;
  the descriptor is a driver-derived placeholder marked `provisional` until Task 8; encoder `fakegpu` and the
  per-camera fallback invariants are Task 10 (it is recorded as `auto` for now); `rotate_every` warns (Task 10);
  each `recording.log` receives every camera's log lines while several record (per-camera filtering in Task 10).
- Camera-scope defaults headless: exposure/gain from the schema (v5.4 values); fps, binning and ROI stay at the
  camera's own values unless the profile sets them (v5.4's GUI default of binning 2 becomes the GUI's choice).

### Task 7: Driver contract and Basler driver

**Files:** `src/camrec/drivers/{base,basler}.py`, `tests/unit/drivers/test_conformance.py` (runs against fake and,
when a camera is attached, basler).

**Turns green:** golden equivalence (with the basler driver over fakepylon), conformance suite.

- [x] Step 1: write `base.py` protocols exactly as plan §5.2 (release semantics, `segment`, `host_ns_at_retrieve`,
  `reopen()`, `None` for unsupported fields).
- [x] Step 2: conformance tests; Step 3: basler driver = v5.4 pylon code behind the contract; capabilities via
  `IsAvailable/IsReadable/IsWritable`. Commit + push.

**Status:** done 2026-12-03.
- `camrec.drivers.basler`: `BaslerDriver`/`BaslerHandle` = v5.4's pylon code (open, `_apply_settings`, binning
  reset of the Sensor stage, ROI clamping, `_neutral_processing` + `_verify_fixed_settings` as `lock_fixed`,
  chunks, grab result handling, stream statistics and camera counters, reconnect by serial) behind the contract.
  Every feature test is `IsValid/IsReadable/IsWritable` (pypylon >= 26.6 returns `PlaceholderParameter`; pypylon
  has no `IsAvailable` method, `IsValid` is its equivalent). No `CAMERA_MODEL` filter: every Basler camera is
  listed. Pixels are pylon's zero-copy buffer until `Frame.release()`, which exits the zero-copy view and releases
  the grab result. Capabilities list Mono8 only until the pixel-format work (plan §5.3). `tick_reset` is set only
  when the first timestamp after a reopen is below the last one (a plain reopen keeps the camera clock).
  `snapshot_config` writes key nodes as JSON, plus a `.pfs` of the full feature set with real pylon.
- `get_driver`: native Basler driver without a fake rig; with a fake rig and `CAMREC_FAKE_ROUTE=pylon`, Basler
  cameras go through the Basler driver over `fakepylon.bound(...)`, which shares the fake driver's devices
  (faults, disconnects, crash). The whole Phase 1 gate also runs on that route.
- `TransportStats.phy_errors` added (v5.4 counts USB link and PHY errors separately).
- Controller (v5.4 behaviour restored): a camera that does not accept fixed brightness settings is refused before
  anything is created; the driver's loss/link counters are polled every second into `pylon_missed`,
  `pylon_failed`, `usb_link_errors`, `usb_phy_errors` events and `cam_reported_drops` (a cross-check; they never
  add to counted loss).
- Fake driver: an out-of-range value is read back with a warning instead of raising (contract).
- Tests: `tests/unit/drivers/test_conformance.py` runs on the fake driver, the Basler driver over fakepylon, the
  Basler driver over pylon's own camera emulator (`PYLON_CAMEMU`, real pypylon 26.10), and a real Basler camera
  when `CAMREC_TEST_HARDWARE=1`. `test_basler_driver.py`: golden v5.4 equivalence through the full recorder and
  the Basler driver, drops by cause, pylon buffer hand-back, refusal of an unfixable camera.
- Not done here: `configure_io` (camera I/O, Task 12); real-hardware conformance has not been run (no camera on
  this machine).

### Task 8: Camera model library core

**Files:** `src/camrec/models/{schema,library,match,probe,qualify,userlib}.py`,
`src/camrec/resources/camera_models/basler/{_dialect/*.toml,a2A2048-114umBAS.toml}`, CLI `camrec models …`.

**Turns green:** all of `test_p1_camera_models.py` except `test_sync_qualification_s1_to_s3` (T13).

- [x] Implement schema `camdesc/1` per docs/design/camera_model_library.md (closed vocabularies, scope-gated
  requirements, conflict classes, demotion rules); built-in a2A2048 descriptor with provenance.
- [x] Matching precedence + `AmbiguousMatch` + family-glob cap; probe (read-only + active with snapshot/restore);
  record tests R1–R8 against the fake driver; exclusions → `ExcludedCamera`. Commit + push.

**Status:** done 2026-12-03. 20 of 21 tests in `test_p1_camera_models.py` are green; the sync one waits for Task 13.
- `camrec.models`: schema (`camdesc/1` vocabularies, scope-gated REC fields, header-first TOML), library
  (built-in < lab < user, `inherits` resolved child-wins), matching (§5 score tuple; exact tie → `AmbiguousMatch`;
  family glob → "inferred"; no match → "provisional" over the generic dialect; unit overlays), probe (passive +
  active with restore; conflicts are class P, camera wins), qualify (R1–R8), `UserLibrary` (revision bump,
  REC edit → record L1, SYNC/electrical edit → sync L1), CLI `camrec models list|show|validate|probe|qualify|
  export|import`.
- Built-ins: `generic/_dialect/sfnc2`, `basler/_dialect/ace2-usb`, `basler/_family/ace2-usb-mono` (`a2A*um*`),
  `basler/a2A2048-114umBAS` (L1: declared, not bench-qualified; line voltages `in.v_abs_max = "to_fill"`, so
  input roles stay off until filled).
- Controller: `CameraSession.descriptor_level(scope)`; `configure(roles=…)` needs a sync-L3 descriptor whose lines
  carry electrical data; `camera_model.resolved.toml` = descriptor + `[session]` (match, levels, conflicts,
  probe). A conflict-free exact L1 match is L2 for that session.
- Deviations: a hand-written validator instead of pydantic (not a dependency). Matching ignores sensor size
  (fake cameras are 64×48); a size difference is a probe conflict instead. On fake rigs R5 is "n/a"
  (simulated clock), R7/R8 are injected (new `host_stall` control); on hardware R7 asks the user and R8 sleeps.
  R3 plans at 90 % of min(resulting fps, declared `max_full_mono8`).
- `RawNode` gained `entries/min/max/inc` (both drivers). Real-camera qualification still needs the bench.

### Task 9: Recording duration

**Files:** `src/camrec/core/duration.py`, controller wiring.

**Turns green:** `test_fixed_duration_stops_on_exact_frame`, `test_fixed_24h_duration_on_virtual_clock` (slow),
`test_free_run_stops_on_user_stop`, `test_free_run_stops_cleanly_at_disk_reserve`,
`test_duration_too_long_via_controller`.

- [x] Frame-exact stop on camera time; host-clock backup; `disk_reserve` clean stop (plan §7.7). Commit + push.

**Status:** done 2026-12-03. The behaviour already shipped with the Controller in Task 6, so no
`core/duration.py`: `Recording._check_duration` (camera time, per segment) and `Recording._monitor` (host-clock
backup 2 s after the deadline while no frames arrive; disk-reserve stop) live in `controller/camera_session.py`.
All five tests are green; `test_fixed_24h_duration_on_virtual_clock` takes ~3.5 min. Added a unit test for the
host-clock backup (camera unplugged for good mid-run). The stop counts N frames for N periods, so a 24 h run at
1 fps records 86 400 frames (the test accepts N or N+1).

### Task 10: Multi-camera

**Files:** `src/camrec/controller/camera_session.py` (×N), `src/camrec/core/encode_service.py` invariants,
`src/camrec/core/ram_budget.py`, frame-tap interface, `rotate_every`.

**Turns green:** all of `test_p1_multicamera.py`.

- [x] EncodeService invariants (plan §7.2): per-recording binding, per-camera fallback, parked jobs, cumulative RAM
  lock accounting, one decision per session. Vendor lock + `available_cameras()`. Commit + push.

**Status:** done 2026-12-03. All 8 tests in `test_p1_multicamera.py` are green (Phase 1 run: 77 pass; the rest
belong to Tasks 11–15). Per-recording binding, vendor lock, `available_cameras()` and one decision per session
were already in place from Task 6. New here:
- **Parked jobs:** a GPU failure that needs the mixed-encoder answer no longer blocks the shared encoder thread
  (up to `MIXED_ASK_TIMEOUT_S` in v5.4's flow). The chunk is requeued with a `PendingAnswer` and other cameras keep
  encoding; the answer (or the CPU default after the timeout) is applied when the chunk comes round again.
  The fallback is still written only into the failing recording's `session.json` (per camera).
- **Cumulative RAM locking:** `core/ram_budget.py` sets the working-set minimum from every live pool (+ 64 MiB) on
  each lock/release, and unlocks a pool once its writer finishes (v5.4 kept only the last pool guaranteed).
  Windows only; elsewhere pools report `unlocked`.
- **Join key includes the ffmpeg version** (from each chunk's info JSON).
- **An approved GPU→CPU fallback counts as mixed** even when every chunk ended up on the CPU (a failure on chunk 0):
  the video was not made with the encoder the recording was bound to, so it gets the MIXED-ENCODERS tag.
- **Fake GPU wired end to end:** `encoder="fakegpu"` (fake rigs with `fake_gpu` only, H.264) encodes with libx264
  under a GPU name; the rig's `gpu_fail_on_chunk` makes it fail on that chunk.
- Not done here: the frame-tap interface (arrives with its consumer, the GUI preview, Task 14) and
  `rotate_every` (with offload, plan §7.6).

### Task 11: Capacity planner and preflight

**Files:** `src/camrec/capacity.py`, `Session.preflight/accept_warnings`.

**Turns green:** capacity tests in `test_p1_capacity_platform.py` and `test_free_run_never_refused_by_duration_rule`.

**Status (2026-12-03): complete.** The planner reports USB, disk throughput and space, encoder,
verification, GPU sessions, RAM, and CPU capacity. It measures the local disk and reads saved encoder
benchmarks when available; the fake rig can supply a deterministic machine profile. Only insufficient
space for one minimal chunk, insufficient RAM for the smallest pool, and insufficient space for a fixed
duration refuse a recording. Free runs report time until the disk reserve. `Session.preflight()` records
the verdicts in `session_group.json`; accepted warnings are marked there. Recording start rechecks the
three hard rules using its applied camera settings before creating a recording folder.

**Verification:** 13 capacity unit tests, all Task 11 acceptance cases, and the complete unit suite
(249 passed, 9 skipped). The focused capacity gate had 25 passed, 3 skipped; its one deselected
platform-services case belongs to Task 14. The full Phase 1 acceptance gate had 86 passed, 4 skipped,
with 18 failures and 8 errors in later tasks (12–16).

### Task 12: Camera I/O and external clock

**Files:** `src/camrec/io_roles.py`, driver line/counter/event support, timing changes (plan §6.5).

**Prerequisite:** bench items §16.1–5 and 9 measured on the a2A2048; record results in the built-in descriptor.

**Turns green:** `test_external_pulses_equal_frames`, `test_missed_triggers_and_pause_are_accounted`,
`test_no_trigger_source_is_reported_not_hung`, `test_ttl_line_status_recorded`, `test_line_budget_enforced`.

**Software status (2026-12-03):** all five hardware-free Task 12 acceptance cases pass. Both the fake
driver and the pylon route configure and read back camera trigger settings. The fake rig models
external pulse gaps, source pauses and camera-latched line changes; triggered recordings carry a
`pulse_index` and count missed trigger pulses separately. The tiny built-in fake a2A wiring fixture
may exercise roles without qualifying a physical camera. Full-size fake cameras, user descriptors,
and physical cameras still require L3 sync qualification and documented electrical limits. The
required §16 bench measurements, physical-line read-back, and real-camera trigger testing remain
open; do not promote the built-in descriptor's sync level until they are recorded.

### Task 13: SyncLink v1, synclink-avr pack, synced groups

**Files:** `src/camrec/sync/{synclink,host,flash}.py`, `src/camrec/testing/sync_sim.py`,
`firmware/synclink-avr/` (source, BSD-3 + LGPL notices), `src/camrec/resources/firmware/synclink-avr/` (manifest, hex).

**Turns green:** all SyncLink/synced-group tests in `test_p1_triggered_and_sync.py`, `test_sync_qualification_s1_to_s3`.

**Software status (2026-12-03):** the CRC-8/SMBUS framing and serial transport have sequence, replay,
reset, and device-clock guards. The simulator drives a pulse train, records independent camera counts,
and exercises group handshake order and S1–S3 in the hardware-free gate. A physical group cannot run yet:
the AVR sketch, compiled and checksum-verified firmware, real serial group integration, and board tests
are outstanding. The simulated reset event does not yet enforce a real segment stop, so this gate is
open despite the acceptance result.

- [ ] Protocol normative per plan §6.4 (CRC-8/SMBUS, seq, 64-bit µs, REPLAY, watchdog, reset detection).
- [ ] Handshake per §6.6; `start_stop_in` armed state; S1–S3 qualification. Commit + push.

### Task 14: Platform services and shutdown accounting

**Files:** `src/camrec/platform/{base,windows,linux,macos}.py`, `src/camrec/resources/udev/69-camrec-cameras.rules`,
CLI `doctor linux`, self-check checks.

**Turns green:** platform tests in `test_p1_capacity_platform.py`, `test_sigterm_counts_tail_loss_and_stops_cleanly`.

**Software status (2026-12-03):** Windows keep-awake and service reporting, Linux logind inhibition,
macOS caffeinate, and Linux doctor/udev guidance are implemented. Windows and Ubuntu platform acceptance
cases pass in the full CI gate. Ubuntu CI cannot acquire a logind inhibitor, which is reported as
unavailable rather than falsely claiming protection. The real recording-PC shutdown and camera-permission
path still needs bench verification.

### Task 15: Qt GUI

**Files:** `src/camrec/ui/{app,record_view,setup_view,advanced,decision_queue,model_library}.py`.

**Turns green:** all `gui` tests in `test_p1_gui_and_build.py`.

**Software status (2026-12-03):** the Qt Record view controls independent cameras, subject IDs,
free/fixed duration (including 24 h), stop, status and verification. It shows an owned, rate-limited
Mono8 preview while recording. The model library and decision queue open without importing Qt in the
core. GUI acceptance passes offscreen. Advanced can passively probe a selected camera outside recording.
Setup now edits camera essentials for the next recording (exposure, gain, fps, binning, ROI,
codec, clock and line roles). The model library window can probe an unknown camera and add an L1
user descriptor without granting sync qualification. Preview before recording, per-camera pop-outs,
the compatibility matrix, and editing advanced nodes are outstanding.

### Task 16: Lab build

**Files:** move `build_portable.ps1` and `portable/*` to `packaging/windows/`; new side-by-side `install.ps1`
(`C:\camrec`, registry `...\Uninstall\camrec`); portable build installs the wheel.

**Turns green:** `test_installer_is_side_by_side_with_v54`, `test_portable_build_smoke` (slow),
`test_wheel_builds_and_installs_in_clean_venv` (slow).

**Software status (2026-12-03):** a clean wheel and portable runtime build pass local and Windows CI smoke tests;
the side-by-side installer has its own path and registry key. The portable bundle now excludes pypylon
and the imageio-ffmpeg executable per `docs/LICENSING.md`; the recording PC supplies them separately.
The uninstall command is installed with the bundle; a temporary install/uninstall smoke passed without
registry writes. Third-party licence notices, end-user installation
testing and the final release gate remain open; do not publish this bundle yet.

### Task 17: Phase 1 gate

**Status (2026-12-03):** the full manual Phase 1 CI gate passed at commit `e9f78a9`:
Ubuntu 114 passed, 2 skipped; Windows 112 passed, 4 skipped ([run](https://github.com/jyotirmay-neuro/camrec/actions/runs/47083279044)).
No real a2A2048 camera, Arduino, or bench measurements are available. The
hardware soaks and physical line/electrical qualification cannot be claimed. CI has a blocking
quick gate for pull requests and a blocking full gate on manual dispatch; pushes still run only
unit tests and the wheel. Keep the long gate manual to avoid repeated Actions runs while the task
is open. The complete local Windows acceptance gate also passed (112 passed, 4 skipped, 60 deselected;
11m58s). Firmware and a real serial group, GUI preview/advanced controls, and distribution licence
notices remain software gaps before the phase can be wrapped. Recording-time Mono8 preview and editable
Setup essentials were added locally after the full CI run; focused Qt and recorder tests passed, but
they are not included in the cited CI gate.

- [x] `py -m pytest tests/acceptance -m phase1` green on Windows and Ubuntu CI (slow tests included, manual job to limit Actions usage).
- [x] Make the acceptance job blocking in CI (quick on PR, full on manual dispatch; no long gate on push).
- [ ] Hardware soaks (plan §13.1 exit 6 and §13.3): 8 h Windows + 8 h Ubuntu with the real a2A2048; synced
  group with a real Arduino running `synclink-avr`.
- [ ] Release notes; tag only if the owner asks (version stays 0.1 unless told otherwise).

---

## Self-review

- Spec coverage: every Phase 1 work stream in plan §13.1 maps to a task (Foundations T1–T4, Settings T5,
  Controller T6, Driver + library T7–T8, Multi-camera T10, Duration T9, I/O T12, Sync device T13, Linux T14,
  Qt T15, Lab build T16, `check` T6, Soaks T17).
- Every acceptance test file in `tests/acceptance/phase1/` is named by at least one task.
