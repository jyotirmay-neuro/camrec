# Align a recording with a DAQ

camrec can align a synced recording to digital events captured by a second
clock. Supply the DAQ file and the digital channel carrying the same barcode
output:

```text
camrec align recordings/session/camera-folder --daq events.csv --channel barcode
```

The result is written to `alignment.json` in the recording folder. Its
`fit.offset_s` and `fit.drift_ppm` describe the DAQ clock relative to
SyncLink time. `residual_max_s` is the largest deviation among matching
barcode words. Keep both the DAQ source and the recording's
`barcode_events.csv` with the result.

CSV input needs `t_s,channel,level` columns; NPY input needs a structured
array with those fields. `t_s` is seconds on the DAQ clock, and `level`
is zero or one at each transition. The optional `camrec[daq]` install also
reads Open Ephys Binary TTL events, SpikeGLX NI digital words, Intan RHD
digital inputs, and TDMS timed channels. Choose the digital channel name
reported by the importer.

The included barcode generator and decoder have been checked against each
other and against simulated DAQ files. **Compatibility with a separate
Allen/Open Ephys or rsync barcode generator has not been established from
recorded samples.** Compare decoded values and pulse timings on both devices
before relying on a cross-device alignment. Intan and TDMS importers also
need checks against actual lab files.

`camrec check` reports `SYNCED: pass` for a SyncLink group only when its
verified pulse total agrees with the camera's recorded pulse IDs. A missing
device log or an unclassified gap cannot produce that verdict.
