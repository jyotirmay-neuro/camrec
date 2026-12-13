# Install camrec on macOS

This is a source installation for an Apple Silicon Mac. There is no macOS app
bundle or installer yet. The hardware-free Phase 2 suite passes on macOS CI;
a complete recording with a physical camera has not been tested on a Mac.
Start with a short, supervised trial; see the [hardware checklist](HARDWARE_VALIDATION.md)
before using it for an experiment.

## Install

Install Git and a native Apple Silicon Python 3.12 with `venv` and `pip`.
Then run in Terminal:

```bash
git clone https://github.com/jyotirmay-neuro/camrec.git
cd camrec
git checkout v0.1
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install '.[basler,gui]'
.venv/bin/camrec self-check
.venv/bin/camrec-gui
```

For a FLIR camera, use `'.[flir,gui]'` and install a compatible Teledyne
Spinnaker SDK with its GenTL producer. Set `CAMREC_GENTL_CTI` to the producer's
`.cti` path and run `.venv/bin/camrec doctor flir`. Teledyne lists Apple Silicon
and macOS 14 or newer for current Spinnaker releases; choose the SDK build for
your Mac. See [Spinnaker requirements](https://softwareservices.flir.com/spinnaker/4.4/guides/maintenance.html)
and [GenTL setup](https://softwareservices.flir.com/Spinnaker/4.4/guides/genicam-gentl.html).

The `basler` extra installs the Basler Python camera driver; the `gui` extra
installs the desktop interface. The command installs camrec from the checked-out
release. After switching to a newer release tag, run the `pip install
'.[basler,gui]'` command again.
See the [external software guide](EXTERNAL_SOFTWARE.md) for the camera SDK,
FFmpeg and optional FFprobe. Install these separately before the first recording.

## If a check fails

- **Camera missing:** confirm that the camera is connected, visible to
  Basler's tools, and listed by `camrec self-check` before recording.
- **FFmpeg fails:** run `.venv/bin/camrec doctor macos` for diagnostics.
  Run `.venv/bin/camrec setup-ffmpeg --download`, or install FFmpeg and run
  `.venv/bin/camrec setup-ffmpeg /path/to/ffmpeg`, then rerun `self-check`.
- **Python package will not install:** check that Terminal is using the
  intended Python 3.12 and Apple Silicon architecture. A compatible package
  wheel must be available for your macOS and Python combination.

Keep the Mac awake and connected to power during a recording. Verify the
output with `.venv/bin/camrec check PATH_TO_SESSION` after the video has
finished encoding. Repeat a long trial on the actual camera, Mac, and output
disk before relying on this installation.

For the ordinary recording workflow, return to the [README](../README.md).
