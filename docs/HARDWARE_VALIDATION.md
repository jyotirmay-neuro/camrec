# Hardware validation due

Version 0.1 has passed hardware-free tests. These checks require a real
camera, SyncLink board, and measured results before a hardware release:

- Camera: pixel format and ROI read-back, FrameID/BlockID gaps, timestamp
  frequency, CRC availability, counter reset and first frame, trigger lines,
  exposure feedback, reconnect, and long capture under disk pressure.
- SyncLink: 3.3 V F-RAM wiring and level shifting, trigger output reset
  behavior, 200 Hz timing and width, six simultaneous edge inputs, 60-second
  replay during host silence, exact `TOTAL` after `STOP`, serial backlog,
  power interruption, and corrupt or absent F-RAM refusal.
- Installer: Windows portable and Setup.exe installation on a clean machine;
  macOS source installation on a Mac; Linux rules and camera access on a clean
  host.

Until these measurements are recorded, physical sync and unattended use are
unqualified. `camrec flash` intentionally requires a verified firmware binary
that is not yet supplied.
