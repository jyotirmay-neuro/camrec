# Phase 2 — Extensions and distribution: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build Phase 2 of camrec (plan §13.2) so that `pytest tests/acceptance -m phase2` passes, then run the
bench and hardware exits.

**Architecture:** Extends the Phase 1 package without changing its contracts: a second driver route (GenTL),
more pixel formats through the same verify gate, more sync packs and modes on the same SyncLink protocol,
post-recording tools (align, NWB, offload), and public, licence-compliant distribution.

**Tech Stack:** Phase 1 stack plus harvesters/genicam, optional PySpin, pynwb/neuroconv/nwbinspector, Pico SDK
(RP2040 firmware).

**Prerequisite:** Phase 1 gate green (Phase 1 plan, Task 17). Same rules: acceptance tests are the spec,
`.venv` only, version stays 0.1 unless the owner says otherwise, never weaken a v5.4 guarantee.

---

### Task 1: GenTL driver and FLIR route

**Files:** `src/camrec/drivers/genicam.py`, optional `src/camrec/drivers/flir.py`, CLI `doctor flir`,
`requirements-lock/py310-numpy1.txt`.

**Prerequisite:** the deferred FLIR `.cti` check (plan §15).

**Turns green:** `test_pylon_never_routes_non_basler_cameras`, `test_doctor_flir_reports_missing_sdk`,
`test_genicam_driver_records_real_camera` (needs_gentl, bench).

- [ ] Unit tests: `allowed_producer` matrix (EULA rule); serial ownership across routes; conformance suite runs
  against genicam with a recorded probe dump.
- [ ] Implement; CI job for the Python 3.10 + NumPy < 2 lock running the golden verify suite. Commit + push.

### Task 2: FLIR dialects and descriptors

**Files:** `src/camrec/resources/camera_models/flir/{_dialect/sfnc2-usb.toml,_dialect/pgr-legacy.toml,BFS-U3-16S2M.toml}`.

**Turns green:** `test_flir_descriptors_and_dialects_ship`, `test_flir_session_with_mixed_flir_models_on_fake_driver`.

### Task 3: Pixel formats

**Files:** `src/camrec/core/pixels.py`, pool/raw/verify/preview changes, fake rig formats.

**Turns green:** `test_pixel_format_roundtrip[*]`, `test_mono12p_and_mono12packed_unpack_differently`.

- [ ] Unit tests per PFNC format: pack/unpack, ffmpeg pix_fmt, PSNR peak = 2^bits − 1, bias in LSBs; FFV1 bit-exact.
- [ ] Remove the Mono8-only capability filter. Commit + push.

### Task 4: Encoders

**Files:** `src/camrec/core/{ffmpeg,encoders,join}.py`, `requirements-lock/*`.

**Turns green:** `test_ffmpeg_version_is_part_of_the_join_key`, `test_pinned_ffmpeg_is_9`,
`test_vaapi_and_videotoolbox_are_registered`, `test_hw_encoder_passes_probe_gate` (needs_gpu_encoder).

- [ ] Re-qualify CRF/GPU quality with `camrec bench` on real footage before bumping imageio-ffmpeg to 0.8.2.
- [ ] Known break (found in Phase 1 Task 2): with ffmpeg 9.0.2 the joined MKV's packet timestamps come back in µs
  where the v5.4-derived PTS-grid check expects the Matroska 1 ms base; fix the timebase handling before the bump.

### Task 5: More sync (RP2040, modes, closed loop, S4–S6)

**Files:** `firmware/synclink-rp2040/` (Pico SDK, BSD-3), resources pack, `src/camrec/sync/modes.py`,
`src/camrec/testing/sync_sim.py` (rp2040 caps), controller `share_clock`, camera-primary wiring.

**Turns green:** all of `test_p2_sync_extended.py`.

- [ ] Closed-loop audit localises loss to wire / exposure_overlap / transport / host (plan §2 item 2).
- [ ] Optional Teensy/ESP32 packs (+1.5 pw each) behind the same protocol. Commit + push.

### Task 6: Barcodes, align, importers, `check` SYNCED

**Files:** `src/camrec/sync/barcodes.py` (reimplemented from published descriptions — never copy Allen/pyControl
code, see LICENSING), `src/camrec/align/{fit,importers/*}.py`, CLI `align`, `check` SYNCED.

**Turns green:** barcode, align, importer (needs_samples) and `test_check_synced_verdict` tests.

### Task 7: NWB export

**Files:** `src/camrec/export/{nwb,neuroconv}.py`, CLI `export-nwb`.

**Turns green:** `test_export_nwb_and_inspector[*]`, `test_export_nwb_archive_transcodes_hevc`,
`test_neuroconv_interface`.

### Task 8: Offload, schedules, alerts

**Files:** `src/camrec/tools/{offload,schedule,alerts}.py`, CLI `offload`, Controller `configure_alerts`.

**Turns green:** `test_offload_verifies_before_any_delete`, `test_schedule_on_virtual_clock`,
`test_alert_webhook_on_error`.

### Task 9: GUI completion

**Files:** `src/camrec/ui/{diagnostics,setup_tests}.py`.

**Turns green:** gui tests in `test_p2_gui_distribution.py`.

### Task 10: Public distribution and licence gate

**Files:** `packaging/windows/build_portable.ps1 -Public`, `packaging/linux/build_tarball.sh`,
`src/camrec/tools/{licence_gate,first_run}.py`, `THIRD_PARTY_LICENSES` generation, CLI `doctor macos`.

**Turns green:** distribution and licence tests in `test_p2_gui_distribution.py`.

- [ ] Bundles strip `imageio_ffmpeg/binaries/`, never contain pypylon or `.cti`; first-run ffmpeg download;
  pypylon from PyPI at first run (LICENSING.md "Bundled builds"). Commit + push.

### Task 11: Phase 2 gate

- [ ] `py -m pytest tests/acceptance -m phase2` green on Windows, Ubuntu and macOS CI.
- [ ] Bench: RP2040 HIL 1 h with forced faults; genicam on the owner's Basler; FLIR BFS when available; lab DAQ
  sample files for importers.

## Self-review

Every Phase 2 work stream in plan §13.2 maps to a task (vendors T1–T2, pixel formats T3, encoders T4, more sync
T5, alignment + standards T6–T8, GUI T9, distribution T10, soaks/bench T11); every test file in
`tests/acceptance/phase2/` is named by a task.
