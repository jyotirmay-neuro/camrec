# Licensing and distribution

camrec's own source code is licensed under the [BSD 3-Clause licence](../LICENSE).
Dependencies and camera SDKs have separate terms. A source installation downloads its Python
dependencies from their respective publishers; this repository does not bundle the Basler pylon
runtime or an FFmpeg executable.

The Windows portable and Setup.exe scripts produce **evaluation builds**. They are not approved
for public redistribution. The build removes bundled pypylon and FFmpeg executables, generates a
third-party licence inventory, and can run a fail-closed public distribution evidence check.
That check still requires complete CPython and native-library notices, Qt source or an applicable
offer, and review of the exact bundled versions before publishing a binary.

The optional `pypylon` package is installed separately by the user for Basler cameras. A local
FFmpeg executable is required for recording. See the publishers' licence terms for those
components before redistributing them.
