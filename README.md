# camrec

A behaviour-video recorder for machine-vision cameras that **never loses a frame silently**: every frame
is written RAW first, every frame is verified after encoding before its RAW is deleted, every loss is
counted with its cause, and timing comes from the camera's own clock.

> **Status: Phase 1 hardware-free acceptance is green on Windows and Ubuntu; physical qualification
> and release work remain open. Version 0.1.**
> The legacy single-file **Basler IR Recorder v5.4** (`basler_ir_recorder.py`,
> [user guide](docs/user_guide_v5.4.md)) remains the baseline. The lab's production copy
> stays in its original folder. This build is not yet a qualified replacement for real camera or sync hardware.

## Where it is going (v6)

- Several cameras per session, run **independently** (own start/stop each), **hardware-synced**, or
  **clock-shared but independently started**.
- Installs **side by side** with v5.4, so the lab's current install keeps working.
- **Basler and FLIR** through a vendor frontend → common backend split. One vendor per session; any mix
  of that vendor's models in one session.
- A **camera model library**: describe any area-scan model of either vendor (probed from a connected
  camera where possible), so it can be supported without code changes; the few excluded camera types
  (line-scan, embedded BCON/MIPI/GMSL, Camera Link, 3D/ToF; confirmed by the owner) are listed in the plan, §5.6.
- Pluggable trigger/TTL/sync hardware: Arduino, Teensy, RP2040 boards as data-only "sync device packs";
  DAQs record our signals with their own software, and `align` maps them afterwards.
- Windows and Linux first-class; macOS (Apple Silicon) best-effort through pip.
- A Qt (PySide6) GUI with a simple Record view and every advanced setting still reachable.
- Install routes: Windows Setup.exe, portable zip, and `git clone` + `pip install`.

Read the plan: **[docs/UPGRADE_PLAN.md](docs/UPGRADE_PLAN.md)**. Supporting material:
[camera model library design](docs/design/camera_model_library.md),
[licensing](docs/LICENSING.md), [toolkit audits](docs/audits/).

## Building it

- **Dev environment:** one dedicated `.venv` (Python 3.12, uv) — see [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
- **Definition of done:** hardware-free acceptance suites in `tests/acceptance/` (`-m phase1`, `-m phase2`),
  written before the code, with the surfaces they rely on in
  [docs/testing/ACCEPTANCE_CONTRACT.md](docs/testing/ACCEPTANCE_CONTRACT.md).
- **Task plans:** [Phase 1](docs/superpowers/plans/2026-12-02-phase1-core-recorder.md),
  [Phase 2](docs/superpowers/plans/2026-12-02-phase2-extensions.md).

## Licence

BSD-3-Clause — see [LICENSE](LICENSE) and [docs/LICENSING.md](docs/LICENSING.md) for dependency
obligations (bundled builds have extra duties for ffmpeg, Qt and the Basler pylon runtime).

## The placeholder name

`camrec` is temporary. Until the real name is chosen, keep it only in these places so a rename is one
search-and-replace: the repo folder, `LICENSE` copyright line, this README, `docs/UPGRADE_PLAN.md`, and (from
the start of Phase 1) the `[project] name`, the `src/camrec/` package directory, the console-script and entry-point group
names in `pyproject.toml`, the udev rule file name, and the platformdirs app name. Choose the final name before
the first release that writes user data, so users' model libraries are not orphaned. The docs write the
console script as `recorder` (plan §10.1).
Do not use Basler, FLIR, GenICam or EMVA in the final name (trademark/endorsement rules, see LICENSING).
