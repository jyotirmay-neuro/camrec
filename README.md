# camrec

camrec records behaviour video from Basler and Teledyne FLIR cameras. It writes
frames to temporary RAW files first, checks the encoded video before clearing
those files, and records frame losses and timing information alongside the
video. You can use the desktop interface or run a saved recording profile from
the command line.

**Current status:** camrec 0.1 is available for supervised evaluation. Tests
with simulated cameras pass, but recording and synchronisation with physical
hardware still need [on-device validation](docs/HARDWARE_VALIDATION.md). Check
your setup before using camrec for an experiment.

## Camera support

| Camera | Version 0.1 status |
| --- | --- |
| Basler | Native `pypylon` driver included; physical camera validation is still pending. |
| Teledyne FLIR USB3/GigE | GenTL driver included. Install the Spinnaker SDK and `camrec[flir]`; physical camera validation is pending. |

FLIR needs the [Spinnaker GenTL producer](https://softwareservices.flir.com/Spinnaker/4.4/guides/genicam-gentl.html)
from Teledyne's SDK. Set `CAMREC_GENTL_CTI` to the full path of its `.cti` file,
or make its directory available through `GENICAM_GENTL64_PATH`. Run `camrec doctor flir`
to check discovery. Supported pixel formats are Mono8/10/12/16, Mono10p,
Mono12p, Mono12Packed, Bayer 8-bit and RGB/BGR8 when the camera advertises
them. Packed frames are stored as 16-bit samples in RAW files. H.264/H.265
recordings of higher-bit-depth frames currently convert to 8-bit video;
the conversion is recorded in the chunk verification data. Use FFV1 for
bit-exact high-depth recordings. Model-specific
timing and electrical features require [hardware qualification](docs/HARDWARE_VALIDATION.md).

Basler can also use its GenTL producer for a headless recording trial. Install
`camrec[gentl]`, set `CAMREC_GENTL_CTI` to a
**Basler** `.cti` file, and add `route = "gentl"` under `[session]` in the
recording profile. The default Basler route remains pypylon. The GenTL route
has passed simulated recording tests but still needs a physical Basler trial.
Run `camrec doctor basler-gentl` to check producer discovery before recording.

## Install from source

You need Git and Python 3.12. Connect your camera and install the
packages for your operating system from a terminal in the cloned repository.

**Windows (PowerShell)**

```powershell
git clone https://github.com/jyotirmay-neuro/camrec.git
cd camrec
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[basler,gui]"
.\.venv\Scripts\camrec.exe self-check
.\.venv\Scripts\camrec-gui.exe
```

For a FLIR camera, install `".[flir,gui]"` in place of `".[basler,gui]"`,
install the Spinnaker SDK, set `CAMREC_GENTL_CTI`, and run
`.\.venv\Scripts\camrec.exe doctor flir` before `self-check`.

**Linux**

```bash
git clone https://github.com/jyotirmay-neuro/camrec.git
cd camrec
python3.12 -m venv .venv
.venv/bin/python -m pip install '.[basler,gui,linux]'
.venv/bin/camrec self-check
.venv/bin/camrec-gui
```

For a FLIR camera on Linux, use `'.[flir,gui,linux]'` and install the matching
Spinnaker SDK and GenTL producer. Set `CAMREC_GENTL_CTI` before starting camrec.

For Apple Silicon Macs, use the separate [macOS installation guide](docs/INSTALL_MACOS.md).
The macOS route has not yet been tested on a Mac. If `self-check` cannot see
your camera or cannot verify FFmpeg, resolve that before recording. On Linux,
`.venv/bin/camrec doctor linux` shows camera permission setup steps.

## Make a recording

In the desktop app, enter a **Subject ID** for each camera, choose **Free run**
or **Fixed duration**, and press **Record**. The app shows the session folder
and reports when the finished video has been verified. Keep the app open while
it finishes encoding and checking the recording.

To record from the command line, create a file named `profile.toml` with your
camera's serial number:

```toml
schema_version = 1

[session]
vendor = "basler"
codec = "FFV1"

[[camera]]
serial = "YOUR_CAMERA_SERIAL"
subject_id = "subject-01"
duration = "00:05:00"
fps = 30
```

Use `vendor = "flir"` for a Teledyne FLIR camera. A session contains cameras
from one vendor; choose the vendor in the desktop app before recording.

Then run the appropriate executable for your operating system:

```text
camrec record --profile profile.toml --output recordings
```

Use `.venv\Scripts\camrec.exe` on Windows or `.venv/bin/camrec` on Linux
and macOS in place of `camrec`. The output folder contains the video,
metadata, events, and a `recording_summary.json` for each recording. A
rotating recording produces several folders under the same session.

## Check or recover a recording

```text
camrec check recordings
camrec timing-report recordings
camrec recover recordings
```

`check` reports whether the joined video and timing pass their checks. Use
`recover` after an interrupted recording to finish encoding any retained RAW
files; it skips recordings that are still active. Keep the original recording
folder until you have checked the result.

## More information

- [Hardware checks and current limits](docs/HARDWARE_VALIDATION.md)
- [macOS source installation](docs/INSTALL_MACOS.md)
- [SyncLink AVR board and wiring](firmware/synclink-avr/README.md)
- [SyncLink RP2040 board and wiring](firmware/synclink-rp2040/README.md)
- [Align video with DAQ events](docs/DAQ_ALIGNMENT.md)
- [Export verified video to NWB](docs/NWB_EXPORT.md)
- [Offload, schedules, and alerts](docs/OPERATIONS.md)
- [Contributing and running tests](docs/DEVELOPMENT.md)
- [Licence and third-party components](docs/LICENSING.md)

camrec's source is licensed under the [BSD 3-Clause licence](LICENSE).
