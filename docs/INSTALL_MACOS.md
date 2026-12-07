# Install camrec from a GitHub clone on macOS

**Status:** best-effort source install for macOS 14 or newer on Apple Silicon. There is no `.app`,
`.pkg`, signing, or notarisation step supplied by this project. The Python dependencies have
published macOS wheels, but no Mac is available for an installation or recording test. Do not use
this route for an unattended experiment until the checks below pass on that Mac.

Use a native Apple Silicon Python 3.12 with `pip` and `venv` available. In Terminal:

```bash
git clone https://github.com/jyotirmay-neuro/camrec.git
cd camrec
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install '.[basler,gui]'
.venv/bin/camrec doctor macos
.venv/bin/camrec self-check --json
.venv/bin/camrec-gui
```

The install command builds **camrec** from this checkout and downloads its dependencies, including
`pypylon` and PySide6, from the package index. It does not install the Windows Setup.exe or alter
the v5.4 recorder. A regular local install is deliberate: after `git pull`, run
`.venv/bin/python -m pip install '.[basler,gui]'` again to install the new source. For development,
`pip install -e '.[basler,gui,dev]'` instead links the checkout into the environment.

The project pins `imageio-ffmpeg` to the tested 0.6 series. The Mac install uses a compatible
OpenCV 4.x wheel because the current OpenCV 5.x Mac wheels require macOS 15. Basler publishes
`pypylon` wheels for macOS 14+ ARM64; the actual camera connection is **not verified here**.

If self-check reports that ffmpeg was killed, inspect the message from `camrec doctor macos`.
An alternative is a system ffmpeg executable, for example from Homebrew's `ffmpeg@7`, selected
for that Terminal session with `IMAGEIO_FFMPEG_EXE`. Homebrew may have to build it from source on
macOS 14; use the executable only after `camrec self-check --json` passes its FFV1 round trip.
The selected ffmpeg and its version are recorded with a recording.

Before recording, confirm that self-check detects the camera, the expected output volume has enough
free space, and the GUI can preview it. Run the hardware acceptance and an eight-hour soak on a Mac
before promoting macOS beyond best-effort. macOS cannot hold shutdown; keep the lid open and review
the reported platform service states. macOS qualification remains pending until these
measurements have been recorded.

Sources for the install route and wheel availability:
[pip local installs](https://pip.pypa.io/en/stable/topics/local-project-installs/),
[Basler pypylon](https://github.com/basler/pypylon/blob/master/README.md),
[pypylon wheels](https://pypi.org/project/pypylon/),
[PySide6 Essentials wheels](https://pypi.org/project/PySide6-Essentials/),
[OpenCV 4.14 wheels](https://pypi.org/project/opencv-python-headless/4.14.0.94/),
[imageio-ffmpeg 0.6 wheels](https://pypi.org/project/imageio-ffmpeg/0.6.0/).
