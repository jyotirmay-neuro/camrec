# Licensing

Status: decided 2026-12-02. Our code is **BSD-3-Clause** ([LICENSE](../LICENSE)). This page records why,
what every dependency requires, and the rules that keep the project compatible. It is not legal advice;
get the institution's tech-transfer sign-off before any public Setup.exe that bundles pypylon/pylon (see "Bundled builds"; plan §15).

## Why BSD-3-Clause

The owner asked for the most compatible open-source licence that won't conflict with our dependencies' licences and how we use them (in-process import, subprocess, bundling).
That means three things: anyone may use it, it can be combined into permissive **and** GPL-2.0/GPL-3.0
projects, and nothing we depend on objects to it.

| Candidate | Verdict |
|---|---|
| **BSD-3-Clause** | **Chosen.** No conflict with any dependency; GPL-2 and GPL-3 compatible; matches the neuro/NWB stack (pynwb, hdmf, neuroconv, numpy, pyserial, pypylon's own code); the non-endorsement clause protects the lab's and institution's names. |
| MIT | Equally compatible; acceptable alternative. |
| Apache-2.0 | Not combinable into GPL-2.0-only projects (FSF position, confirmed by apache.org). |
| MPL-2.0 | Compatible via its Secondary-License clause, but adds file-level copyleft friction. |
| LGPL/GPL | **Conflicts**: our process loads the proprietary pylon runtime (inside the pypylon wheel), PySpin, and the GenICam runtime (no-modification licence). GPL code cannot be distributed combined in-process with them. |

## Dependencies and how we use them

| Dependency | Licence | How we use it | Constraint on us |
|---|---|---|---|
| pypylon (binding code) | BSD-3-Clause | imported | none |
| **pylon runtime inside the pypylon wheel** | **Basler pylon EULA (proprietary)** | loaded in-process | rules out GPL for our code; see "Basler pylon" below |
| GenICam runtime (`genicam` wheel; GenApi inside pylon) | EMVA GenICam licence: redistribution allowed **without modification** | loaded in-process | never patch or rebuild it |
| numpy | BSD-3 (+ bundled OpenBLAS BSD, GCC runtime with exception) | imported | none |
| opencv-python-headless | Apache-2.0; bundles LGPL-2.1 FFmpeg libs (dynamic) | imported | none |
| Pillow | MIT-CMU (bundles FreeType under FTL) | imported | FreeType credit in docs |
| imageio-ffmpeg (Python) | BSD-2-Clause (its wheel also contains a GPL-3.0 ffmpeg binary) | imported | bundled builds must strip `imageio_ffmpeg/binaries/` (see "Bundled builds" item 1) |
| **ffmpeg executables** (gyan.dev, BtbN, evermeet builds) | **GPL-3.0** (static, with x264/x265) | **separate process only** (argv + pipes = aggregation) | must never be loaded in-process |
| PySide6-Essentials / shiboken6 | LGPL-3.0-only (or GPL) | imported, unmodified shared libraries | keep replaceable; see "Bundled builds" |
| harvesters | Apache-2.0 | imported | none |
| Spinnaker / PySpin | Teledyne FLIR EULA (proprietary) | imported when the **user** installed it | never redistributed by us |
| pyserial, psutil, platformdirs, jeepney, tomli, tomlkit, jsonschema, pydantic | BSD-3 / MIT | imported | none |
| pynwb, hdmf, neuroconv, ndx-events, nwbinspector | BSD-3 | imported (`nwb` extra) | none |
| hatchling, pytest, ruff | MIT | build/dev only | none |

### Firmware (sync device packs)

Our firmware **sources** are BSD-3-Clause too (`firmware/LICENSE`, plus `firmware/NOTICE` naming each
board core). The cores they link are licensed separately:

| Board | Core | Obligation when we ship a prebuilt binary |
|---|---|---|
| Arduino Uno/Nano/Mega | ArduinoCore-avr + ArduinoCore-API, **LGPL-2.1-or-later**; avr-libc BSD | ship the LGPL text, our full sketch source + pinned core version + build command (so users can relink), and the core source at that version in the same Release; avr-libc notice |
| RP2040 | Raspberry Pi Pico SDK (BSD-3), TinyUSB (MIT) | notices only. Use the bare Pico SDK, **not** arduino-pico (that would add LGPL duties) |
| Teensy 4 | PJRC cores (MIT-style + a clause about the target-device list in flashing tools) | notices; re-check the clause before adding a GUI flasher |

The bootloader already on a board is not distributed by us. If an in-app flasher bundles avrdude
(GPL-2.0-or-later), it runs as a subprocess and its source is attached to the Release.

## Basler pylon

- The pypylon wheel's code is BSD-3, but **the wheel as installed carries the proprietary pylon runtime**
  (pypylon `setup.py`: "Other/Proprietary License … contains pylon which is under the pylon license").
  Never describe it as "BSD-3" in notices.
- The EULA's acquisition licence allows pylon **solely to operate Basler hardware**. The `genicam` driver
  must never route FLIR or other cameras through pylon's GenTL consumer or producers.
- Never redistribute vTools, Data Processing, CodeMeter, Basler documentation, or the pylon SDK installer.
- Do not use Basler, GenICam or EMVA names or logos to promote the project (including the package name
  and README badges).

## Bundled builds (Setup.exe, portable zip, Linux tarball)

pip installs from a clone redistribute no third-party Python dependency: users fetch them from PyPI themselves. The GitHub repo, wheels and Release assets do distribute our prebuilt firmware (`resources/` .hex/.uf2), so the firmware obligations above apply to them too.
Bundled builds do redistribute, and two findings change how v6 bundles:

1. **ffmpeg: do not ship the gyan.dev binary.** It is GPL-3.0, statically linked with ~20 libraries, and
   only the FFmpeg commit is published — we cannot provide its Complete Corresponding Source. Choose one:
   - **(a, recommended)** ship no ffmpeg; the installer or first run downloads it from the upstream
     builder into a user folder and sets `IMAGEIO_FFMPEG_EXE`; or
   - **(b)** ship a BtbN `gpl` build and attach to every Release the FFmpeg source at the exact tag, the
     build-script commit and every dependency source tarball the scripts fetched.
   Never ship the osxexperts (macOS arm64; "educational purposes only", source unidentifiable) or
   Zeranoe builds.
2. **pypylon / pylon: prefer not to bundle.** The EULA treats a bundle that includes pylon as a
   "Derivative" that must carry a licence "at least as restrictive" as the EULA, which sits badly with
   BSD-3. Install pypylon from PyPI at install time or first run, so the user accepts Basler's EULA
   directly. If it is ever bundled, do so only after tech-transfer sign-off, ship the pylon EULA and
   third-party file, keep files unmodified, and add an end-user notice scoped to the pylon component.

Every bundled build also needs, generated in CI from the lock file:

- `THIRD_PARTY_LICENSES/` built from PEP 639 `License-Expression` and `License-File` core metadata (dist-info `licenses/` folder) (not trove
  classifiers — PySide6 and shiboken6 have none). CI fails on unknown, GPL-only, AGPL or non-commercial
  licences.
- **Qt/PySide6 (LGPL-3.0):** separate, unmodified DLL/.pyd files in a plain folder (no static linking,
  no one-file freeze); LGPL-3.0 and GPL-3.0 texts; Qt/PySide notices in the About box; the exact Qt and
  pyside-setup source attached to each Release or a 3-year written offer.
- opencv-python-headless: Apache-2.0 + LICENSE-3RD-PARTY.txt; LGPL-2.1 text for its FFmpeg libraries and a
  pointer to that FFmpeg version's source. numpy: LICENSE.txt + LICENSES_bundled.txt. Pillow: LICENSE +
  FreeType credit. harvesters: Apache-2.0 + NOTICE.
- CPython runtime: PSF licence plus OpenSSL, libffi, zlib, bzip2, xz, sqlite and Tcl/Tk notices.
- A CI check that no PySpin wheel, Spinnaker DLL, or Basler/FLIR `.cti` producer is in the repo, the
  Release assets or the installer.
- Release gate: regenerate and diff `THIRD_PARTY_LICENSES`; confirm source bundles are attached (or that
  ffmpeg and pypylon are not bundled); About dialog and installer licence page list the licences.

**Note on the existing v5.4 builds** (`dist/BaslerRecorder_Setup.exe`, `BaslerRecorder.zip` in the lab
folder): they bundle both the gyan.dev ffmpeg and the pylon runtime. That is fine for running on the lab's
own PCs; passing copies to people outside the lab is a redistribution that would need the obligations
above.

## Rules for contributors (traps to avoid)

- Never make the code GPL/LGPL-only, and never import a GPL-only Python package in-process. Use PySide6,
  **never PyQt** (GPL or commercial).
- Use only LGPL Qt modules (PySide6-Essentials). Qt Charts, Data Visualization, Graphs, Virtual Keyboard,
  Quick 3D and other GPL/commercial add-ons are banned; use pyqtgraph (MIT) or our own widgets.
- Never load ffmpeg in-process from a GPL build (PyAV against GPL ffmpeg, ctypes to GPL libav*, BtbN
  `gpl-shared`). ffmpeg stays a subprocess.
- Never copy code from GPL projects we audited (pyMultiVideo, pyControl, Open Ephys GUI, Syntalos) or from
  the Allen Institute sync-barcode sketch/AllenSDK decoder (Allen Institute Software License: not open
  source). Implement protocols such as the barcode format and Rsync from their published descriptions.
  iblrig (MIT), imgstore (BSD-3) and harvesters (Apache-2.0) may be borrowed from with attribution;
  aravis (LGPL-2.1) may be called, not copied.
- Never vendor PySpin, Spinnaker, pylon SDK installers, vTools, CodeMeter or any `.cti` producer.
- Never patch or rebuild GenICam/GenApi binaries.
- Contributions are accepted under BSD-3-Clause with a DCO `Signed-off-by:` line.
- Before bundling the `nwb` extra, re-run the licence scan over its transitive tree.
