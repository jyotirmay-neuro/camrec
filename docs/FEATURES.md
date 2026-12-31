# What you can do with camrec

camrec helps you record camera video for experiments and find out whether the
recording captured what you expected. You can use its desktop window or start
a recording from a saved setup.

## Record one or many cameras

- **Run several cameras at once.** Start and stop each camera independently,
  including when the cameras cover different subjects or different experiments.
  Each camera has its own subject ID and recording result.
- **Use different camera brands.** camrec supports Basler, Teledyne FLIR and PiOpsin
  network cameras (a Raspberry Pi with a camera module).
  Different models of the same brand can run in one session. Basler and FLIR
  cameras use separate sessions.
- **Record cameras in sync.** For one experiment with multiple views, connect
  qualified trigger hardware so the cameras share timing. You can also keep
  a common clock running while starting and stopping individual cameras at
  different times.
- **Choose how long to record.** Stop manually, set a fixed duration up to
  24 hours, or schedule a recording from the Python interface. Long recordings
  can rotate into successive parts without intentionally dropping frames.

## Choose a camera setup that fits the experiment

- Start with an included video preset for exact image values or a smaller
  8-bit video file. camrec also includes camera model definitions for some
  Basler and FLIR variants.
- If your model is not in the library, inspect it and create a custom camera
  definition. Change settings in the window and save your own recording
  profile for reuse; unknown models need extra checks before electrical or
  synchronised roles can be trusted.
- Preview the camera and drag a rectangle over the live image to choose the
  area to record. This reduces the number of pixels in each frame, which can
  reduce storage and may increase achievable recording speed. The result
  depends on the camera and computer; check the frame rate before a study.
- Choose exposure, gain, frame rate, image format, and duration for each
  camera. A setup can be run through the desktop window or from a saved
  profile without the window.
- In **Setup**, each camera has its own recording settings. In **Advanced**,
  select a camera to inspect its additional controls; settings labelled
  Session or App are shared. A synchronised group's frame rate is set once
  for the group, so its camera frame-rate controls show that common value.
- In the separate **Display** tab, adjust brightness, contrast, or gamma for
  one camera's preview. These changes do not affect the recorded image.
  camrec shows a visible warning on that camera's tile while its preview
  appearance differs from the saved video.

## Choose how cameras follow time

- **Individual recording:** each camera runs on its own clock and has its own
  start and stop controls.
- **External TTL trigger:** a pulse source outside camrec can trigger a
  qualified camera input. This can be used for one camera or several cameras
  driven by the same source.
- **SyncLink group:** a compatible board sends camera triggers and records
  feedback, so camrec can compare intended pulses with captured frames.
- **Camera-led group:** one camera's output can trigger other cameras. A
  shared SyncLink clock can also keep independently started cameras on a
  common pulse timeline.

The available wiring choices depend on the specific camera and board. The
physical timing and electrical behavior of these routes still need bench
validation; see [hardware validation](HARDWARE_VALIDATION.md).

## Set up and watch a recording

- See several camera previews together in a tiled main view, or pop out an
  individual camera. Each camera window keeps its own Preview, Record, Stop,
  and Dock controls.
- Monitor each camera's state while recording.
- Watch each camera's recording state and view live information about buffer
  use, pending video work, free disk space, USB errors, and recent frames.
- Check whether the computer has enough disk, memory, camera bandwidth, and
  processing capacity for the setup before starting.
- Add a camera model to the model library, inspect its features, and review
  which recording or sync roles have been qualified.

## Keep and check the result

- camrec writes the camera data first and checks the finished video before
  discarding the temporary source. If recording stops unexpectedly, it can
  recover unfinished video from that source.
- See how many frames were recorded, whether any are missing, and what the
  available camera and computer evidence says about the cause. A timing
  report helps identify irregular capture.
- Use a simple check command to see whether a recording is complete, its
  timing passes, and a synchronised group has matching pulse evidence.
- Copy finished recordings to another disk with a file-by-file integrity
  check. Source files can be removed after the copy has been verified.

## Connect video to other research data

- Align recorded video with digital events from a data-acquisition system
  when both contain matching barcode signals. camrec reads several common
  DAQ formats and can export verified video with frame times to NWB.
- Use camera trigger and exposure signals to relate video to other
  equipment. camrec does not take over the DAQ or require it to run the
  cameras.
- Send an error alert to a webhook and set daily recording times through
  the Python interface.

## What needs checking on your setup

Version 0.1 has passed simulated recording tests. Real Basler and FLIR cameras,
SyncLink boards, GPU encoders, DAQ sample files, and long unattended runs
still need checks on the intended equipment. Physical barcode and illumination
outputs are not yet qualified. There is no public installer or binary release.
See [hardware validation](HARDWARE_VALIDATION.md) before an experiment.

For supported image formats, video verification, output files, command names,
optional packages, and extension points, see the separate
[technical details](TECHNICAL_DETAILS.md).
