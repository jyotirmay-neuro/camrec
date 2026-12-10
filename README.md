# camrec

A behaviour-video recorder for machine-vision cameras that **never loses a frame silently**: every frame
is written RAW first, every frame is verified after encoding before its RAW is deleted, every loss is
counted with its cause, and timing comes from the camera's own clock.

> **Status:** Version 0.1 is under development. Hardware-free tests pass; physical camera and
> sync-device qualification is pending. Do not rely on it for an unattended experiment yet.

## What it supports

- Independent Basler camera recordings, subject IDs, fixed or free duration, RAW-first writing,
  frame-preserving file rotation, per-chunk verification, recovery, and completeness checks.
- A camera-model library with probe and qualification tools. Models without required evidence retain
  limited capabilities.
- A Qt (PySide6) interface and headless TOML profiles. Simulated synced groups are testable without
  hardware; physical SyncLink use is not yet qualified.
- Windows and Linux source installs; a [best-effort macOS source install](docs/INSTALL_MACOS.md).
- A Windows portable bundle and side-by-side Setup.exe build for lab evaluation. Public binary
  distribution is held pending third-party notice and source review.

## Installation and development

- **Dev environment:** one dedicated `.venv` (Python 3.12, uv) — see [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
- **macOS source install:** [docs/INSTALL_MACOS.md](docs/INSTALL_MACOS.md) (best-effort; no Mac validation yet).
- **Tests:** `.venv/Scripts/python.exe -m pytest tests/unit` on Windows, or
  `.venv/bin/python -m pytest tests/unit` on Linux and macOS. Hardware acceptance is still due.
- **Physical tests due:** [docs/HARDWARE_VALIDATION.md](docs/HARDWARE_VALIDATION.md).

The project name is **camrec**.

## Licence

BSD-3-Clause — see [LICENSE](LICENSE) and [docs/LICENSING.md](docs/LICENSING.md) for dependency
obligations (bundled builds have extra duties for ffmpeg, Qt and the Basler pylon runtime).
