# Software to install alongside camrec

The Windows installer, Linux installer and Windows portable copy provide the
camrec application. A cloned copy or Python wheel provides the same application
after `pip install`. **Vendor camera software is obtained separately.** The
binary installers and portable copy omit an FFmpeg executable. A pip install
may supply FFmpeg through `imageio-ffmpeg`; check it with `camrec self-check`.
Install these on the computer that will record, then run `camrec self-check`.

**Easiest route: the camrec window.** Open camrec, go to the **Check & fix** tab
and click **Run all checks**. Select any item marked NEEDS ATTENTION or PROBLEM
to see the exact steps for your installation. The buttons **Download FFmpeg**,
**Choose FFmpeg...**, **Install Basler support**, **Install FLIR support** and
**Choose FLIR GenTL producer...** do the steps below for you; **Check Basler
cameras** and **Check FLIR cameras** run `camrec doctor basler` and
`camrec doctor flir`. Vendor SDKs that need their own installer (Teledyne
FLIR Spinnaker, the Basler pylon USB driver on Windows) still come from the
camera maker. On the Ubuntu installer, packages are installed by an
administrator: the tab shows the `sudo` command to paste into a terminal.

## Basler camera

Install Basler's `pypylon` package for your operating system and Python version.
For a cloned source installation, use the `basler` extra in the
[README commands](../README.md#install-from-a-cloned-copy); pip installs
`pypylon` with camrec. For a Windows installer or portable copy, follow the
commands in the included `HOW TO USE.txt`. For the Ubuntu installer, run
`sudo /opt/camrec/runtime/bin/python -m pip install pypylon` in a terminal.
Confirm that the camera appears in
Basler's own tools, then run `camrec self-check`.

## PiOpsin camera

A [PiOpsin](https://github.com/jyotirmay-neuro/piopsin) camera is a Raspberry
Pi with a camera module, on the network. On the recording computer click
**Install PiOpsin support** in **Check & fix**, or use the `piopsin` extra with
pip (both need Git). Cameras on the same network, or connected directly to the
computer, are found by themselves. For one behind a router enter its address
with **Camera addresses...**. **Check PiOpsin cameras** runs
`camrec doctor piopsin`, which also measures the network and says whether a
camera still holds frames of an interrupted recording.

## Teledyne FLIR camera

Install the Spinnaker SDK and its **GenTL producer** from Teledyne FLIR for your
operating system and camera. Install camrec's `flir` extra when using pip; it
provides the Python `harvesters` package, but not the vendor SDK or `.cti`
producer. Set `CAMREC_GENTL_CTI` to the full path of the installed producer
before starting camrec. Then run `camrec doctor flir` and `camrec self-check`.
With the Ubuntu installer, install the Python bridge using
`sudo /opt/camrec/runtime/bin/python -m pip install harvesters`.
For example, in PowerShell:

```powershell
$env:CAMREC_GENTL_CTI = 'C:\path\to\Spinnaker_GenTL.cti'
.\.venv\Scripts\camrec.exe doctor flir
```

On Linux or macOS, use `export CAMREC_GENTL_CTI=/path/to/producer.cti` and
`.venv/bin/camrec doctor flir` for a cloned installation. For a packaged
installation, use the `camrec` command instead of the `.venv` path. The
[macOS guide](INSTALL_MACOS.md) includes platform-specific steps.

## FFmpeg and FFprobe

camrec needs FFmpeg to encode and verify video. On a Windows portable copy,
run the command in `HOW TO USE.txt`:

```powershell
.\runtime\python.exe -m camrec setup-ffmpeg --download
```

For a cloned copy or installer, run `camrec setup-ffmpeg --download` using the
installed camrec command, or install FFmpeg yourself and run
`camrec setup-ffmpeg PATH_TO_FFMPEG`. The latter command stores that path for
future launches. Run `camrec self-check` afterward and verify the video test
passes. FFprobe is a separate executable; install the matching version from
FFmpeg and put it on your `PATH` if a workflow reports that FFprobe is missing.

## Optional hardware and exports

TTL synchronization requires the appropriate camera wiring and, for SyncLink,
its board and firmware. These are physical components and are not supplied with
the software. Check the [hardware validation guide](HARDWARE_VALIDATION.md)
before relying on synchronization or camera output lines. Other optional
export integrations are installed with the extras documented in
[`pyproject.toml`](../pyproject.toml); install only the integration your
workflow needs. If `camrec self-check` or an export command reports a missing
package, install that named extra in the same Python environment as camrec.
