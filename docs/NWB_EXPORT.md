# Export video to NWB

```text
camrec export-nwb recordings/session/camera-folder --out video.nwb
```

The NWB file contains an external video reference and one timestamp per
recorded frame. Keep the referenced video with the NWB file. Use `--archive`
to transcode H.265 to an H.264 archival copy and verify every transcoded
frame against the original before the NWB file is written.

camrec carries the recording's subject ID into NWB. Camera profiles do not
contain subject age, sex or species, so camrec leaves those fields empty.
NWB Inspector will report them as missing. Add those details from the
experiment's verified records before submitting the file to an archive.
H.265 is outside the Inspector's documented recommended codec set; some
Inspector releases do not check video codecs. Use `--archive` for an H.264
copy. The exporter does not invent scientific metadata to clear findings.
