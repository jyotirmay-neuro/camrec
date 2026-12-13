# Licence and third-party software

camrec's source code is available under the
[BSD 3-Clause licence](../LICENSE).

Installing camrec from source also installs Python packages with their own
licences. Basler's `pypylon` package and FFmpeg are separate components;
check their publishers' terms if you plan to copy or redistribute them.

There is currently no public camrec installer or portable binary release.
`packaging/windows/build_portable.ps1 -NoInstaller -Public` makes a local
evaluation copy from the pinned dependency set. It excludes camera SDKs and
removes the FFmpeg executable from `imageio-ffmpeg`. On the recording computer,
run `camrec setup-ffmpeg --download` to fetch FFmpeg into your user data folder,
or install FFmpeg separately and run `camrec setup-ffmpeg PATH_TO_FFMPEG`.
Install the camera SDK separately. The downloaded executable is for local use;
it is not added to a camrec bundle. Install FFprobe separately if needed.

`THIRD_PARTY_LICENSES/inventory.json` lists installed packages and outstanding
review items. The build is not an approval to redistribute. Before publishing
any bundle, collect notices for the exact CPython and native libraries, provide
the required Qt source or written offer, and complete a human licence review.
`packaging/windows/check_distribution.py` blocks a release until the evidence
is included. The Linux evaluation builder has the same SDK and FFmpeg
exclusions; a Linux binary release has not been qualified.
`packaging/linux/build_deb.sh` can build an Ubuntu 24.04 evaluation `.deb` with
a desktop launcher. Its `--public` option uses the same distribution evidence
gate. No Linux installer is published until that gate and an install test on a
clean Ubuntu machine pass.
