# Licence and third-party software

camrec's source code is available under the
[BSD 3-Clause licence](../LICENSE).

Installing camrec from source also installs Python packages with their own
licences. The installer and portable builds omit camera SDKs and the FFmpeg
executable. The [external software guide](EXTERNAL_SOFTWARE.md) gives users
the installation steps for those components.

There is currently no public camrec installer or portable binary release.
`packaging/windows/build_portable.ps1 -NoInstaller` makes a local evaluation
copy from the pinned dependency set. The `-Public` switch enforces the
distribution evidence gate. The build excludes camera SDKs and
removes the FFmpeg executable from `imageio-ffmpeg`. On the recording computer,
run `camrec setup-ffmpeg --download` to fetch FFmpeg into your user data folder,
or install FFmpeg separately and run `camrec setup-ffmpeg PATH_TO_FFMPEG`.
Install the camera SDK separately. The downloaded executable is for local use;
it is not added to a camrec bundle. Install FFprobe separately if needed.

`THIRD_PARTY_LICENSES/inventory.json` lists installed packages and outstanding
review items. Some pinned packages use older metadata without a PEP 639
`License-Expression`. The collector records their exact release, checked legacy
licence field and copied notice; the pyserial 3.5 licence is retained from its
upstream release. A new or changed version remains a review item.

The build is not an approval to redistribute. Before publishing any bundle,
collect notices for the exact CPython and native libraries, include the Qt
LGPL terms and exact corresponding source or an approved written offer, supply
replacement instructions, and complete a human licence review. Qt's own
[LGPL guidance](https://www.qt.io/development/open-source-lgpl-obligations)
describes these requirements. A wheel's alternative LGPL/GPL expression does
not itself mean that camrec must be GPL licensed, but choosing the LGPL route
requires meeting its conditions.
The Windows Setup.exe build copies the licence from the exact Inno Setup
compiler used to produce that installer into its third-party notices.
`packaging/windows/check_distribution.py` blocks a release until the evidence
is included. The Linux evaluation builder has the same SDK and FFmpeg
exclusions; a Linux binary release has not been qualified.
`packaging/linux/build_deb.sh` can build an Ubuntu 24.04 evaluation `.deb` with
a desktop launcher. Its `--public` option uses the same distribution evidence
gate. No Linux installer is published until that gate and an install test on a
clean Ubuntu machine pass.
