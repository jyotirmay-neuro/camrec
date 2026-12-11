# Licence and third-party software

camrec's source code is available under the
[BSD 3-Clause licence](../LICENSE).

Installing camrec from source also installs Python packages with their own
licences. Basler's `pypylon` package and FFmpeg are separate components;
check their publishers' terms if you plan to copy or redistribute them.

There is currently no public camrec installer or portable binary release.
The Windows build scripts in this repository are for making local evaluation
copies. Those scripts leave the camera SDK and FFmpeg executable for the
recording computer to supply. Anyone distributing a compiled bundle must
check the notices and distribution terms for the exact Python, Qt, FFmpeg,
camera SDK, and other native components included in that bundle.
