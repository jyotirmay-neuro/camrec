# Using camrec with real hardware

camrec 0.1 has passed the hardware-free Phase 2 suite on Windows, Ubuntu, and
macOS CI with simulated cameras and sync devices. The checks
below have **not** been completed with a physical camera and board. Until they
are, use camrec only for supervised trial recordings and keep another way to
capture important data.

## Before recording with a camera

1. Run `camrec self-check` on the recording computer. Confirm that FFmpeg
   passes its round trip and the intended camera appears. Check free space
   separately on the volume where recordings will be saved.
2. Make a short recording at the planned resolution, frame rate, exposure,
   codec, and number of cameras. Inspect the video and run `camrec check` on
   its session folder.
3. Compare the recorded frame IDs, timestamps, camera counters, and reported
   losses with the camera's own diagnostics. Check that the camera accepted
   the requested pixel format, region of interest, and frame rate.
4. Repeat with the camera disconnected and reconnected, a nearly full output
   disk, and a recording long enough to test encoding, rotation, and recovery.
   Confirm that interrupted recordings retain their RAW files and that
   `camrec recover` can finish them.

These trials need to be repeated on each recording computer and camera model
before an unattended run.

The Basler pypylon and GenTL routes and FLIR Spinnaker GenTL driver are implemented. None
has completed an on-device qualification for this version. For FLIR, include
GenTL buffer release, reconnect during multi-camera recording, chunk timestamps,
frame IDs, and the camera's transport counters in the trial. Unknown counters
remain unreported; a verified video alone does not establish zero camera loss.
For Basler GenTL, repeat the buffer release, reconnect, timestamp, frame ID,
and counter checks with a Basler producer. Test the same serial through pypylon
and GenTL separately; both routes must respect the same recording lock.

For each planned pixel format, record a short FFV1 trial and confirm that
`camrec check` reports a bit-exact video. Check Mono12p and Mono12Packed on
the actual camera model, because their wire layouts differ. For H.264 or
H.265 at more than 8 bits, inspect the recorded 8-bit conversion before
using it for analysis.

The FFmpeg 9 upgrade and VAAPI/VideoToolbox paths have passed software tests
only. Before using a hardware encoder, run the encoder check on that computer
and compare decoded trial footage with its RAW frames. Repeat the quality and
join checks at the intended resolution, frame rate, and recording duration.

## Before using SyncLink

The [AVR firmware source](../firmware/synclink-avr/README.md) and
[RP2040 firmware source](../firmware/synclink-rp2040/README.md) are provided
for board builders. No tested firmware binary is supplied, so `camrec flash`
currently refuses to upload either pack.

- Check the camera's trigger and exposure-output voltage limits against the
  actual wiring. The external F-RAM needs a 3.3 V supply and level shifting
  when used with a 5 V AVR.
- Measure trigger timing and pulse width through the intended 4–200 Hz range.
  Verify feedback and TTL capture with all planned inputs active.
- For the RP2040 pack, check all four F-RAM chip IDs, cross-chip reads and
  writes, replay capacity, and the intended 4–500 Hz range. Measure GPIO
  interrupt latency and edge timestamp error with all six inputs active.
- Disconnect the host serial link, reconnect it, and confirm replay of the
  retained events. Test more than 60 seconds of continuous input, a power
  interruption, and corrupt or absent F-RAM.
- Confirm that a stopped run reports the exact pulse total and that every
  camera's frame count agrees with its trigger and feedback counts.

Do not treat a simulated sync-group test as evidence that a physical board,
camera, or cable is qualified.

## Installation checks

Try the complete installation and a recording on the computer that will be
used. Windows portable and installer builds, Linux camera permissions, and
the [macOS source installation](INSTALL_MACOS.md) still need clean-machine
testing. On a Mac, also confirm that the computer stays awake for the entire
run.
