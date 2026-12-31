<p align="center"><img src="docs/images/logo.png" alt="camrec logo" width="96"></p>

# camrec

**camrec is a desktop app with windows and buttons (a GUI) for recording
behaviour video from Basler and Teledyne FLIR cameras.** You choose cameras,
set them up, record and check your videos with the mouse; no terminal is
needed. It writes frames to RAW files in the recording folder first, checks the
encoded video before clearing those files, and records frame losses and timing
information alongside the video. A command line is also available for saved
recording profiles and scripts.

### Download camrec 0.1

| Computer | Download | Then |
| --- | --- | --- |
| Windows 10/11 | [**camrec-0.1-setup.exe**](https://github.com/jyotirmay-neuro/camrec/releases/download/v0.1/camrec-0.1-setup.exe) | Run it, then open **camrec** from the Start menu |
| Windows, no install rights | [Portable ZIP](https://github.com/jyotirmay-neuro/camrec/releases/download/v0.1/camrec-0.1-windows-portable.zip) | Extract the whole folder, run `START camrec.bat` |
| Ubuntu 24.04 (amd64) | [**camrec_0.1_amd64.deb**](https://github.com/jyotirmay-neuro/camrec/releases/download/v0.1/camrec_0.1_amd64.deb) | Open it in your package installer, then start **camrec** from the applications menu |
| macOS, other Linux | [Install from source](#install-from-a-cloned-copy) | Needs Git and Python 3.12 |

All files are on the [v0.1 release page](https://github.com/jyotirmay-neuro/camrec/releases/tag/v0.1).

### What it looks like

The **Record** tab: each camera gets a live preview, a subject name, a
duration and its own Record button (shown here with two simulated cameras).

![camrec Record tab with two camera previews](docs/images/record-tab.png)

The **Check & fix** tab checks this computer and fixes missing software with
one button each.

![camrec Check & fix tab](docs/images/check-and-fix-tab.png)

**Current status:** camrec 0.1 is available for supervised evaluation. Tests
with simulated cameras pass, but recording and synchronisation with physical
hardware still need [on-device validation](docs/HARDWARE_VALIDATION.md). Check
your setup before using camrec for an experiment.

## Install camrec

**Choose the simplest available option for your computer:**

1. **Installer:** on Windows, download [Setup.exe](https://github.com/jyotirmay-neuro/camrec/releases/download/v0.1/camrec-0.1-setup.exe)
   and open camrec from the Start menu. On Ubuntu 24.04 (amd64), download the
   [`.deb` installer](https://github.com/jyotirmay-neuro/camrec/releases/download/v0.1/camrec_0.1_amd64.deb),
   install it, then open camrec from the applications menu.
2. **Windows portable copy:** download the [portable ZIP](https://github.com/jyotirmay-neuro/camrec/releases/download/v0.1/camrec-0.1-windows-portable.zip),
   extract the *whole* folder, then run `CHECK this PC.bat` and
   `START camrec.bat`. It does not need a Python installation.
3. **Clone and install with pip:** available now on Windows, Linux and macOS.
   Install Git and Python 3.12, then copy the commands under
   [Install from a cloned copy](#install-from-a-cloned-copy). This also works
   when no installer is available for your computer.
4. **Python wheel:** available on the release page for people who already use
   Python environments. It needs a compatible Python installation and the
   same separately installed camera and video tools described below.

On Ubuntu, if the downloaded `.deb` does not open in your package installer,
run `sudo apt install ./camrec_0.1_amd64.deb` from its download folder.

**After installing, open camrec and go to the _Check & fix_ tab.** It checks
this computer and fixes the usual gaps with one button each: _Download FFmpeg_,
_Install Basler support_, _Install FLIR support_ and _Choose FLIR GenTL
producer_. Every remaining problem is listed with the exact steps for your
installation. Recordings are saved in `Documents/Camrec` in your home folder
unless you choose another folder on the Record tab (_Change..._); avoid folders
synced by OneDrive or Dropbox.

Every route needs the camera software for the camera you connect. Basler uses
`pypylon`; Teledyne FLIR uses Spinnaker and its GenTL producer. Binary packages
do not include these vendor components or an FFmpeg executable. A pip install
may supply FFmpeg through a dependency; `self-check` verifies it. Follow the
[external software guide](docs/EXTERNAL_SOFTWARE.md) after installation and run
`camrec self-check` before your first recording.

## Download v0.1

The [v0.1 release page](https://github.com/jyotirmay-neuro/camrec/releases/tag/v0.1)
has the Windows and Ubuntu 24.04 installers, portable ZIP,
[Python wheel](https://github.com/jyotirmay-neuro/camrec/releases/download/v0.1/camrec-0.1-py3-none-any.whl),
and [source archive](https://github.com/jyotirmay-neuro/camrec/releases/download/v0.1/camrec-0.1.tar.gz).
You can also clone the repository and install from the tagged source using the
instructions below.

## What camrec can do

- **Record with multiple cameras.** Run cameras in sync for different views of
  one experiment, or start and stop them individually for different subjects
  and experiments happening at the same time.
- **Use Basler or FLIR cameras.** Different models of one brand can share a
  session. Included camera definitions and starter video presets help you get
  started; you can configure and save your own setup for other models.
- **Set up recordings in a window.** Preview each camera, choose its settings
  and duration, drag over the live image to crop the area you record, watch
  its status, and save setups to use again. A smaller area can reduce file size
  and may allow faster recording. A saved setup can also run without the window.
- **Choose how cameras are timed.** Let each camera run on its own, use an
  external TTL trigger, or use a SyncLink board or camera output to keep
  multiple cameras in step. Cameras in a sync group use one shared frame rate.
  The hardware routes still need bench validation.
- **Tune each camera without changing the saved image by accident.** Setup
  gives each camera its own exposure, gain, crop and other recording settings.
  Display brightness, contrast and gamma change only the preview; camrec
  shows a notice when the screen image differs from the saved video.
- **Check that the video is complete.** camrec verifies finished video, reports
  missing frames and timing problems, and can recover after an interruption.
- **Connect video with other data.** Use camera timing signals, align with
  recorded digital events, and export video with frame times for analysis.
- **Manage the work after recording.** Check whether the computer can handle
  the planned setup, copy verified files to another disk, schedule recordings,
  and receive error alerts.

See the [full feature list](docs/FEATURES.md) for everyday use and the separate
[technical details](docs/TECHNICAL_DETAILS.md) for formats, files, commands,
and extension points. The simulated tests do not establish performance on a
particular camera, DAQ, or SyncLink board.

## Camera support

| Camera | Version 0.1 status |
| --- | --- |
| Basler | Recording driver included; physical camera validation is pending. |
| Teledyne FLIR USB3/GigE | Recording driver included; vendor camera software is required; physical camera validation is pending. |
| [PiOpsin](https://github.com/jyotirmay-neuro/piopsin) network cameras (a Raspberry Pi with a camera module) | Development version only, not in 0.1. Recording driver included; tested with simulated cameras; physical camera validation is pending. |

See [technical camera support](docs/TECHNICAL_DETAILS.md#recording-and-camera-control)
for driver routes, image formats, and vendor setup. Model-specific timing and
electrical features require [hardware qualification](docs/HARDWARE_VALIDATION.md).

## Install from a cloned copy

You need [Git](https://git-scm.com/downloads) and
[Python 3.12](https://www.python.org/downloads/). Copy the commands for your operating system into
a terminal. They download the camrec source, create a private Python environment
inside it, and install camrec and its desktop interface with pip. Install your
camera's software using the [external software guide](docs/EXTERNAL_SOFTWARE.md).

**Windows (PowerShell)**

```powershell
git clone https://github.com/jyotirmay-neuro/camrec.git
cd camrec
git checkout v0.1
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[basler,gui]"
.\.venv\Scripts\camrec.exe self-check
.\.venv\Scripts\camrec.exe
```

For a FLIR camera, install `".[flir,gui]"` in place of `".[basler,gui]"`,
install the Spinnaker SDK, set `CAMREC_GENTL_CTI`, and run
`.\.venv\Scripts\camrec.exe doctor flir` before `self-check`.

**Linux**

```bash
git clone https://github.com/jyotirmay-neuro/camrec.git
cd camrec
git checkout v0.1
python3.12 -m venv .venv
.venv/bin/python -m pip install '.[basler,gui,linux]'
.venv/bin/camrec self-check
.venv/bin/camrec-gui
```

For a FLIR camera on Linux, use `'.[flir,gui,linux]'` and install the matching
Spinnaker SDK and GenTL producer. Set `CAMREC_GENTL_CTI` before starting camrec.

For Apple Silicon Macs, use the separate [macOS installation guide](docs/INSTALL_MACOS.md).
The macOS software acceptance suite passes on a macOS CI runner; a clean
source install with a physical camera has not been checked. If `self-check` cannot see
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

Use `vendor = "flir"` for a Teledyne FLIR camera and `vendor = "piopsin"` for a PiOpsin camera. A session contains cameras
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

- [Full feature list](docs/FEATURES.md)
- [Technical details and formats](docs/TECHNICAL_DETAILS.md)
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
