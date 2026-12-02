# Camera model library: descriptor schema `camdesc/1` and window design

Status: design draft, 2026-12-02. Produced by a research workflow (our code, the Basler and FLIR catalogues) and self-critiqued; summarised in [UPGRADE_PLAN.md](../UPGRADE_PLAN.md) section 5.6. Values marked `to_probe` / `to_fill` are filled by the probe or from datasheets; nothing here is bench-verified yet.



Abbreviations used below:
- **Levels.** REC = required_to_record. SYNC = required_for_sync: required only when the camera has a sync, trigger or output role. FEAT = required_for_feature: required only when that feature is enabled. OPT = optional.
- **Probe column.** "P:" means the value can be read from a connected camera (node path given). "A:" means active probe: write, then read back, with the camera state restored afterwards. "T:" means a test grab. "M" means manual only (datasheet or user). "B" means a bench measurement during qualification.

---

## 0. Deduplication decisions (what was merged, moved or dropped)

**1. Three layers, not one.** The researchers' fields fall into three layers, and only the first is a camera-model descriptor.
- **Model descriptor (this schema):** facts about a model, a family or a unit.
- **Dialect preset:** an abstract descriptor that a model descriptor inherits. It holds the shared node-name dialect:
  - `basler.ace2` (ace 2, boost R, dart M/R);
  - `basler.classic_gige`;
  - `basler.classic_usb` (ace classic USB, dart classic, pulse);
  - `flir.sfnc2` (BFS, ORX, FFY, FG);
  - `flir.pgr_legacy` (GS3, CM3, FL3, BFLY);
  - `generic.sfnc2`.
- **Driver-route profile (code, not data):** facts about pylon, PySpin or GenTL rather than about a camera:
  - grab-result fields;
  - the device-removed mechanism;
  - the default TLStream / stream-grabber node names;
  - the buffer-count node;
  - CRC check calls;
  - SDK version.

  The descriptor can only *override* a route default, for example a model-specific stream counter. So these researcher fields move to route profiles: `events.device_removed`, `grab.result_fields`, `sdk.route_and_versions`, and the default names in `transport.buffer_policy`. SDK and producer versions are still recorded in every probe stamp and qualification record.

**2. Merged duplicates.**
- `identity.model_match` and `identity.family` → `match.*` plus `identity.family` / `identity.dialect`.
- `nodes.exposure*` and `controls.exposure` → `nodes.exposure_time` plus `controls.exposure`.
- `pixel.formats`, `image.pixel_formats`, `pixel.max_value` and `pixel.adc_bit_depth` → `[[pixel.formats]]`. Each entry derives max_value from its significant bits.
- The three binning entries (`binning.*` and `image.binning`) → `[[binning.stages]]`.
- `metadata.chunks`, `metadata.chunk_nodes`, `chunk.*` and `metadata.crc_kind` → `[metadata.chunks]` plus `metadata.*` semantics.
- `timing.timestamp_tick_hz` and `timing.timestamp_tick` → `timing.tick_hz` plus `timing.tick_source`.
- `transport.link_throughput`, `transport.throughput_limit` and `transport.bandwidth` → `[transport.link]`.
- `transport.stream_loss_counters`, `stream.loss_counters` and `transport.loss_stats` → `[transport.loss_counters]`.
- `config.user_sets` and `usersets` → `[baseline]`.

**3. Derived, not stored.**
- `ui.labels` (built from identity, sensor and binning).
- `binning.default` (computed suggestion, overridable).
- `defaults.*` (clamped to the probed limits).
- `acquisition.mode` (in the dialect preset).

---

## 1. File skeleton (TOML)

```toml
schema = "camdesc"
schema_version = 1
id = "basler/a2A2048-114umBAS"     # stable, unique, "<vendor>/<slug>"
revision = 4                       # incremented on every save
inherits = "basler/_dialect/ace2-usb"   # optional; abstract presets set abstract = true
abstract = false
[meta]          # title, authors, created, updated, notes, datasheet_urls
[match]         # A
[identity]      # A
[sensor] [roi] [[binning.stages]] [binning]   # B
[[pixel.formats]] [pixel]                     # C
[timing] [metadata] [metadata.chunks]         # D
[nodes] [controls] [defaults]                 # E
[processing]                                  # F
[[io.lines]] [io]                             # G
[trigger] [counters] [timers] [events]        # H
[transport] [transport.link] [transport.buffers] [transport.loss_counters]   # I
[baseline] [verify] [[verify.bench]] [[verify.known_issues]]                 # J
[provenance]    # "dotted.key" = {src="probe|datasheet|bench|user|inherited|default", ref="url|doc p.", date="", by=""}
[qualification] # written only by the app; see §3
```

A value is always a plain TOML value. Provenance lives in the separate `[provenance]` table, keyed by the dotted field path, so the content stays readable. Any field may hold the sentinel string `"to_probe"`, which means "fill at the next probe". Validation treats it as missing for qualification, but not for L1 (declared).

---

## 2. Field catalogue

### A. Identity and matching

| Key | Type / unit | Level | Probe / M | Default | Validation |
|---|---|---|---|---|---|
| match.vendor | enum {basler, flir} | REC | P: pylon `DeviceInfo.GetVendorName()`; PySpin TLDevice `DeviceVendorName`; GenTL `DeviceVendorName`. Normalised through an alias table ("Basler AG"→basler; "FLIR", "Teledyne FLIR", "Point Grey Research"→flir). | – | Must equal the session vendor (§7). |
| match.model | str (exact) | REC* | P: `DeviceModelName` | – | Exactly one of `model` or `model_glob`. |
| match.model_glob | str (fnmatch, case-sensitive) | REC* | – | – | Literal prefix of at least 3 characters. Lint warns when it overlaps another glob in the library. `*` alone is forbidden. |
| match.firmware | version range, e.g. `">=1908.0.165.0, <2000"` | OPT | P: `DeviceFirmwareVersion` | any | Parsed by the vendor parser: FLIR dotted numeric; Basler numeric tokens extracted from the string, with exact string equality as fallback. |
| match.interfaces | list enum {usb3, gige, gige5, gige10, cxp} | REC | P: `GetDeviceClass()` / `TLType` / `DeviceLinkSpeed`, plus the model suffix | – | Non-empty. Embedded interfaces (BCON/MIPI, GMSL) and Camera Link are permanently excluded (plan §5.6): no PC-side timestamps, chunks or events, embedded hosts only, or a frame grabber is needed. |
| match.routes | list enum {pylon, pyspin, gentl} | OPT | – | all routes the vendor supports | Each route must have a driver installed to qualify on it. |
| match.serials | list str | OPT (unit overlays only) | P: `DeviceSerialNumber` | [] | Allowed only in files with `kind="unit_overlay"`. |
| identity.family | enum per vendor (ace2, ace_classic, dart, boost, pulse, bfs, bfs_bd2, oryx, firefly, forge, gs3, cm3, fl3, bfly) | REC | P: regex on the model plus `DeviceFamilyName` | from glob | Must agree with the suffix regex, otherwise warn. |
| identity.dialect | enum (presets above) | REC | P (heuristic): `ExposureTimeAbs` available ⇒ classic_gige; `VideoMode` or any `pgr*` node, or a TriggerSelector without FrameStart ⇒ pgr_legacy | from `inherits` | Must equal the inherited preset's dialect. |
| identity.scan_type | enum {areascan} | REC | P: `DeviceScanType`; fallback: AcquisitionLineRate present and AcquisitionFrameRate absent ⇒ line scan | areascan | Linescan is always refused (racer, racer 2). |
| identity.color | enum {mono, bayer_rg, bayer_gb, bayer_gr, bayer_bg} | REC | P: `PixelColorFilter`, Bayer* entries in PixelFormat (read after ReverseX/Y) | – | A colour model is limited to Mono8 until plan Phase 2 (pixel formats), with a warning that colour Mono8 is processed Y, not raw. |
| identity.shutter | enum {global, rolling, global_reset} | SYNC | P: `SensorShutterMode` where present; else M | – | rolling or global_reset ⇒ `io.exposure_active_mode` must be set before exposure_out is allowed. |
| identity.sensor_name | str | OPT | M | – | – |
| identity.sfnc_version | str | OPT | P: `DeviceSFNCVersionMajor/Minor/SubMinor` | – | Recorded, never matched on. |
| identity.export_controlled | bool | OPT | M (SWIR and UV variants) | false | Informational banner only. |

\* One of the two is required.

### B. Sensor, geometry, ROI and binning

| Key | Type / unit | Level | Probe / M | Default | Validation |
|---|---|---|---|---|---|
| sensor.width_px, sensor.height_px | int px | REC | P: `SensorWidth`/`SensorHeight`; else `WidthMax`/`HeightMax` at binning 1 with offsets 0 | – | 16–65535. Must equal the probe exactly (conflict class P). |
| sensor.default_roi | [w, h] px | OPT | P: Width/Height after loading the baseline user set | full | Must fit within the sensor. |
| sensor.pixel_size_um | float µm | OPT | M | – | > 0 |
| roi.width_inc, height_inc, offset_x_inc, offset_y_inc | int px, per binning factor | FEAT (ROI tool) | P: `.Inc` of Width, Height, OffsetX, OffsetY after setting each binning stage | – | At least 1. Lint warns if it is not a power of two. |
| roi.min_width, roi.min_height | int px | FEAT | P: `.Min` | – | ≤ the sensor size |
| roi.write_order | list str | OPT | M; A: detected by a failed write | `["OffsetX=0","OffsetY=0","Width","Height","OffsetX","OffsetY"]` | Tokens are limited to those four nodes. |
| roi.requires_stopped | bool | OPT | A: write during a short test acquisition | true | – |
| binning.stages | array {selector (BinningSelector value, or "" when the camera has no selector), factors_h, factors_v, modes (logical list), speed_gain enum {yes, no, unknown}, applies enum {pre_debayer, post_debayer, mono}} | FEAT | P: `BinningSelector` entries; `BinningHorizontal/Vertical` Min/Max/Inc per stage; mode enum entries. A: write and read back each factor. | [] (no binning) | Every listed factor must read back unchanged, unless it is listed in `binning.coerce`. Stage names must exist on the probe. |
| binning.coerce | table {"3"=2} | OPT | A: write and read back | {} | Each coerced value must also be listed in factors. |
| binning.mode_names | table logical {average, sum} → vendor value | FEAT | P: `BinningHorizontalMode` entries | dialect (Basler Average/Sum; FLIR Average/Additive) | – |
| binning.via_video_mode | bool | FEAT | P: `VideoMode` present and BinningHorizontal read-only | false | true only in the pgr_legacy dialect |
| binning.side_effects | list str (free text, e.g. "sensor binning turns BslVignettingCorrectionMode Off") | OPT | M | [] | – |
| decimation.factors | list int | OPT | P: `DecimationHorizontal/Vertical` limits | [1] | Recorded alongside the ROI. |

### C. Pixel formats and bit depth

| Key | Type / unit | Level | Probe / M | Default | Validation |
|---|---|---|---|---|---|
| pixel.formats[] | array of {pfnc (PFNC name), vendor_name (exact PixelFormat entry), container_bits {8,16,24}, significant_bits, packing enum {none, pfnc_lsb (Mono10p/12p), gev_packed (Mono12Packed/Mono10Packed), legacy_raw}, endian {le, be}, ffmpeg_pix_fmt} | REC | P: `PixelFormat` entries, `PixelSize`, `PixelDynamicRangeMax`. Packing is a fixed table keyed on vendor_name, confirmed with a test pattern during qualification. | – | Every vendor_name must map to an unpacker the driver implements, so the packing values are a closed set. Mono8 must be present until Phase 2 (pixel formats). Mono12Packed and Mono12p are never treated as the same. max_value = 2^significant_bits − 1 is checked against `PixelDynamicRangeMax` where that node exists. |
| pixel.adc_bit_depths | list int | REC when the node exists | P: `AdcBitDepth` entries | – | For each format, significant_bits ≤ the selected ADC depth. |
| pixel.big_endian_node | str | OPT | P: `PixelBigEndian` (pgr_legacy) | – | If present it is forced to little-endian during apply, and the read-back is checked. |
| pixel.color_mono_is_processed | bool | REC if colour | M (Basler doc: Y of YCbCr) | true | – |
| pixel.isp_node | str | FEAT | P: `IspEnable` | – | Forced off for raw Bayer. |

### D. Timing, metadata and chunks

| Key | Type / unit | Level | Probe / M | Default | Validation |
|---|---|---|---|---|---|
| timing.tick_hz | float Hz | SYNC (camera time is still recorded raw without it) | P: `GevTimestampTickFrequency`; or 1e9/`TimestampIncrement` (ns per tick); otherwise M. Basler USB and ace 2 have no node, so the 1e9 value comes from the datasheet. | none | 1e6–1e10. **Runtime check at every session start** (§4): camera ticks are compared with the host monotonic clock over at least 10 s. |
| timing.tick_source | enum {node, increment, declared} | SYNC | derived | – | "declared" requires a provenance ref. |
| timing.tick_hz_ptp | float Hz | FEAT (PTP) | P: re-read after enabling PTP | – | Required when ptp.available is true (classic GigE: 125 MHz becomes 1 GHz). |
| timing.timestamp_bits | int {32, 64} | SYNC | P: `ChunkTimestamp`.Max | 64 | – |
| timing.latch_point | enum {exposure_start, exposure_end, frame_start_trigger, selectable, unknown} | SYNC | P: `BslChunkTimestampSelector` or Forge `AcquisitionImageTimestamp` ⇒ selectable; otherwise M or B (test S6) | unknown | "unknown" in a synced group produces a skew warning (§7). |
| timing.latch_nodes | {latch, value, reset} | SYNC | P: `TimestampLatch`/`TimestampLatchValue`/`TimestampReset`, or `GevTimestampControlLatch`/`GevTimestampValue`/`GevTimestampControlReset` | dialect | – |
| timing.ptp | {available bool, enable_node} | FEAT | P: `PtpEnable` / `GevIEEE1588` | false | – |
| metadata.chunks | table logical → {selector, data_node}. Logical names: timestamp, frame_id, frame_counter, exposure_time, gain, crc, line_status, counter_value, trigger_counter, serial_data. | REC (at least one frame index source, see metadata.frame_id_source) / SYNC (timestamp, line_status) | P: `ChunkModeActive` writable; `ChunkSelector` entries. T: every data_node readable on one test grab. | dialect | Each data_node must be readable on the test grab. A missing chunk is recorded as None, never as 0. |
| metadata.frame_id_source | enum {chunk_frame_id, chunk_frame_counter, block_id} | REC | derived from the chunks | block_id | – |
| metadata.frame_id_bits / metadata.block_id_bits | int {16, 32, 64} | SYNC / REC | P: data node .Max; GVSP v1 ⇒ 16; otherwise M | 64 / 64 | Used by the wrap-aware gap counter. A backwards step is counted as a wrap only when it fits the declared width; otherwise it is a reset. |
| metadata.frame_id_counts_internal_drops | enum {yes, no, unknown} | SYNC | B (test R8) | unknown | unknown ⇒ losses are labelled "unclassified (camera/transport)". |
| metadata.line_status_latch | enum {exposure_start, exposure_end, unknown} | SYNC | P: the chunk name (`ExposureEndLineStatusAll` ⇒ exposure_end); otherwise B (test S4) | unknown | – |
| metadata.line_status_delay_frames | int | SYNC | B (S4); known-issue table (FLIR F-1791) | 0 | 0–2 |
| metadata.crc_kind | enum {sdk_check, chunk_value_only, none} | OPT | P: ChunkSelector plus the route | none | sdk_check only on pylon. |
| metadata.chunk_dims_quirk | bool | OPT | T (classic GigE −1 width/height) | false | – |
| metadata.chunks_locked_during_acquisition | bool | OPT | A | true | If true, enable_metadata must run before start(). |
| metadata.snapshot_nodes | list str | OPT | P: existence | dialect | – |

### E. Node-name mapping to SFNC, and controls

`[nodes]` maps a **closed logical vocabulary** to an ordered candidate list. The probe keeps the first candidate that `IsAvailable` and is writable or readable as required, and writes it to `[nodes.resolved]`. Each entry has the form `{candidates=[...], kind=enum{float_us, float_db, raw_int, bool, enum, cmd}}`.

Logical keys:
- exposure_time, exposure_time_effective, exposure_mode, exposure_time_mode;
- gain, gain_selector, black_level, black_level_enable;
- frame_rate, frame_rate_enable, frame_rate_auto, resulting_frame_rate;
- acquisition_mode, acquisition_stop_mode;
- trigger_selector, trigger_mode, trigger_source, trigger_activation, trigger_delay, trigger_delay_enable, trigger_overlap;
- line_selector, line_mode, line_source, line_inverter, line_format, line_status_all, line_filter;
- user_output_selector, user_output_value;
- counter_selector, counter_event_source, counter_value, counter_duration, counter_reset;
- timer_selector, timer_duration, timer_trigger_source;
- user_set_selector, user_set_load, user_set_default;
- sequencer_mode;
- link_throughput_limit, link_throughput_mode, link_speed;
- device_temperature;
- test_pattern.

Level and validation:
- exposure_time, gain, frame_rate (or its explicit absence) and resulting_frame_rate are REC; the rest follow their feature.
- A candidate name outside the dialect vocabulary is allowed only with `custom=true`. Lint then warns that the driver will use generic GenApi access with no adapter.

`[controls]`:

| Key | Type / unit | Level | Probe / M | Default | Validation |
|---|---|---|---|---|---|
| controls.exposure | {min_us, max_us, inc_us, per_mode = {Standard=[..], UltraShort=[..]}} | REC | P: limits of the resolved node in each ExposureTimeMode | – | min < max. Read-back tolerance is max(1 µs, 0.2 %) unless `readback_tol_us` is set. `exposure_time_effective` (BslEffectiveExposureTime) is used for FrameMeta when present. |
| controls.gain.kind | enum {db, raw_linear, raw_log, raw_inv_log, table, unknown} | REC | P: whether the node is dB or Raw (node unit); M: the formula | – | raw_linear needs `k` (gain_db = k·raw). raw_log needs `ref` (20·log10(raw/ref)). raw_inv_log needs `n` (−20·log10((n−raw)/n)). table needs ≥ 2 points. unknown ⇒ gain_db=None and gain_raw is recorded. |
| controls.gain.min, max | float (dB or raw) | REC | P | – | – |
| controls.gain.analog_max_db | float dB | OPT | M | – | Above this value the UI shows a note that gain is digital. |
| controls.frame_rate.present | bool | REC | P | – | false ⇒ the GUI fps field is disabled; free-run fps comes from exposure and throughput only (old dart/pulse, some boA). |
| controls.frame_rate.enable_type | enum {bool, enum} | REC if present | P: interface type of the resolved enable node | bool | – |
| controls.frame_rate.max_full_mono8 | float fps | OPT | P: resulting rate at full ROI, minimum exposure, binning 1 | – | Seeds the planner; verify warns if the live value is more than 5 % below. |
| defaults.exposure_us, gain_db, fps | float | OPT | M, clamped to the probe | 10000 / max(0, gain.min) / min(30, max_full) | Within limits. |

### F. Neutral processing and auto features

| Key | Type | Level | Probe / M | Default | Validation |
|---|---|---|---|---|---|
| processing.autos_off | array {node, off_value} (ExposureAuto, GainAuto, BalanceWhiteAuto, BlackLevelAuto, pgrExposureCompensationAuto, FrameRateAuto, Bsl*Auto …) | REC | P: each node's enum contains the off value; A: write and read back | dialect | Every listed node that exists must read back Off, otherwise recording is blocked. The probe also lists *every* `*Auto` node found; any not in the list is lint error E-F1 ("unhandled auto"). |
| processing.neutral | array {node, value, tol} (LUTEnable=false, Gamma=1.0, GammaEnable(d)=false, BslBrightness=0, BslContrast=0, DigitalShift=0, SharpeningEnable=false, …) | REC | P: IsWritable; A | dialect | Read-back is checked within tol. Missing nodes are skipped, but the probe report lists them. |
| processing.observe | list nodes (DefectCorrectStaticEnable, Ffc*, Vignetting) | OPT | P | [] | Logged in the snapshot, not forced. |
| processing.sequencer_off | array {node, value} (SequencerMode=Off, SequenceEnable=false, feature-sequence nodes) | REC | P: presence | dialect | Must read back off. |
| processing.color | {balance_white_auto_off, color_transform_off} | REC if colour | P | – | Ratios are logged (§5.3). |

### G. I/O lines (electrical specs and allowed roles)

`[[io.lines]]`, one entry per physical line:

| Key | Type / unit | Level | Probe / M | Default | Validation |
|---|---|---|---|---|---|
| name | str (LineSelector value) | SYNC | P: LineSelector entries | – | Must exist on the probe. |
| direction | enum {in, out, inout} | SYNC | P: LineMode entries / writability | – | – |
| kind | enum {opto_in, opto_out, gpio_open_collector, gpio_open_drain, gpio_push_pull, lvttl, nonisolated_in} | SYNC | M | – | – |
| pin, connector | int, str | OPT | M | – | – |
| shared_with | enum {none, vout, vaux, uart, power_in} | SYNC | M | none | Any value other than none ⇒ a warning on every role. |
| in.v_low_max, in.v_high_min, in.v_abs_max | float V | SYNC for input roles | M | – | v_low_max < v_high_min < v_abs_max. **Without in.v_abs_max no input role is allowed and no wiring is suggested.** |
| in.i_min_ma, in.i_max_ma | float mA | SYNC for opto_in | M | – | min < max |
| in.delay_rise_us, in.delay_fall_us | [min, max] µs | SYNC | M; B (S3) | – | Feeds the group skew budget (§7). |
| out.type | enum {open_collector, open_drain, push_pull} | SYNC for output roles | M | – | – |
| out.pullup_v_min, out.pullup_v_max | float V | SYNC for output roles | M | – | For the ace 2 GPIO: 3.3–24 V. |
| out.i_max_ma, out.internal_pullup_ohm | float | SYNC for output roles | M | – | – |
| power_enable_node | str (e.g. V3_3Enable) | FEAT | P | – | – |
| line_mode_values | table {input, output, strobe, trigger} → vendor value | SYNC | P: LineMode entries | dialect | pgr_legacy has four values; sfnc2 has two. |
| line_sources | table role → LineSource value (exposure_out → ExposureActive; frame_wait → FrameTriggerWait or FrameBurstTriggerWait; user_out → UserOutputN; legacy → Strobe) | SYNC | P: LineSource entries | dialect | Each mapped value must exist on the probe for that line. |
| exposure_out_offset_us | float µs | SYNC | M; B (S3) | 0 (provenance "default" ⇒ unverified) | e.g. GS3-U3-41C6 strobe = exposure − 23 µs |
| allowed_roles | list enum {trigger_in, ttl_in, barcode_in, exposure_out, frame_wait_out, primary_trigger_out, user_out} | SYNC | derived from direction and kind; the user may restrict it | derived | A role must be compatible with the line's direction and kind. |
| filter | {node, min_us, max_us} | FEAT | P: LineDebouncerTime / LineFilter* | – | – |

Other I/O keys:
- `io.exposure_active_mode`: {node, all_pixels_value}. SYNC when the shutter is rolling. Probed (`ExposureActiveMode`).
- `io.line_budget`: optional, M. A list of named profiles, as in plan §6.8. The Setup wizard computes the profiles from allowed_roles; this key only adds names and notes.

### H. Trigger, counters and events

| Key | Type | Level | Probe / M | Default | Validation |
|---|---|---|---|---|---|
| trigger.frame_selector | str | SYNC | P: TriggerSelector entries. Prefer FrameStart; else ExposureStart (pgr_legacy). | dialect | Must be in the probed entries. |
| trigger.burst_selector | str | OPT | P (FrameBurstStart / AcquisitionStart) | – | – |
| trigger.sources | list (Line*, Software, Counter*, Timer*, Action*, CXPTrigger*) | SYNC | P per selector | – | – |
| trigger.activations | list, normalised to SFNC {RisingEdge, FallingEdge, AnyEdge, LevelHigh, LevelLow} | SYNC | P | – | The SFNC names are mandatory (plan §3.1 shorthand corrected). |
| trigger.overlap | enum {always, free_run_only, configurable, none, register_mode14, unknown}, plus {node, values} | SYNC | P: `OverlapMode` / `TriggerOverlap` ⇒ configurable; otherwise M or B (S2) | unknown | unknown ⇒ the triggered-rate preflight assumes no overlap: max rate = 1/(exposure + readout). |
| trigger.readout_us | table binning → µs, or {node} | SYNC | P: `SensorReadoutTime` (Basler) where present; else B | – | – |
| trigger.missed_behaviour | enum {ignored_event, ignored_silent, delayed, queued} | SYNC | M; B (S2) | – | ignored_silent ⇒ test S2 must show that counter polling detects the loss, otherwise sync is limited to "unaudited". |
| trigger.delay_requires_enable | bool | OPT | P (TriggerDelayEnabled) | false | – |
| trigger.width_mode | bool | FEAT | P: ExposureMode contains TriggerWidth | – | – |
| trigger.buffered_burst | bool | OPT | P (Forge BufferedBurstMode) | false | If true it must be forced off, or host-time modelling is disabled. |
| counters.selectors / event_sources | list | SYNC | P | – | – |
| counters.value_readable, counters.in_chunk | bool | SYNC | P | – | At least one is needed for loss check 2. |
| counters.bits | int | SYNC | P: CounterValue .Max; else M | – | – |
| counters.at_limit | enum {wrap, stop, unknown} | SYNC | M (dialect default); B (S5) | dialect | – |
| counters.counts_ignored_edges | enum {yes, no, unknown} | SYNC | B (S2) | unknown | unknown ⇒ loss check 2 reports "bounded, not exact". |
| counters.classic_chunk_map | table (Framecounter → Counter2, Triggerinputcounter → Counter1) | OPT | M | dialect | – |
| timers | {selectors, duration_kind {us, raw_timebase}, max} | FEAT | P | – | – |
| events.map | table logical {trigger_missed, frame_start, exposure_end, buffer_overrun, event_overrun, temperature} → vendor name (FrameTriggerMissed ≡ FrameStartOvertrigger) | SYNC (trigger_missed, if any) | P: EventSelector entries; EventNotification writable; `Event<Name>Timestamp` / `Event<Name>FrameID` readable after selection | dialect | An absent trigger_missed event is allowed. The summary must then state which loss check ran. |

### I. Transport, bandwidth and buffers

| Key | Type / unit | Level | Probe / M | Default | Validation |
|---|---|---|---|---|---|
| transport.link | {limit_node, mode_node, min_Bps, max_Bps, current_node, affects_readout bool} | FEAT (multi-camera planner) | P; affects_readout is M (dart rolling shutter) | – | When several cameras share a controller, the planner sets the limit if the node exists; otherwise it can only warn. |
| transport.gige | {packet_size_node, packet_delay_node, max_packet, jumbo_ok, default_delay_us} | FEAT (GigE) | P; jumbo_ok by A (a test grab at 9000) | – | ADSpinnaker caveat: a reported 9000 may be untrue, with a fallback of 1440. |
| transport.buffers | {min_count, max_count, target_bytes, handling_mode} | REC | P: pylon `MaxNumBuffer` or Spinnaker `StreamBufferCountManual`.Max; route default names | min 50, target 256 MiB × bytes_per_pixel, mode OldestFirst | handling_mode must be OldestFirst or equivalent; a "Newest*" mode is refused. |
| transport.loss_counters | table logical {missed, failed, incomplete, dropped, lost, resync, resend, failed_packet} → node | REC | P: stream and device nodemap enumeration | route default | Counters that are absent are None. At least one must exist, or the summary says "transport loss counters unavailable". |
| transport.device_error_counters | table → node (BsliTransferDroppedBlockCount, BsliNumUsbLnkErrors, BsliNumUsbPhyErrors, GevStatistic*, TransmitFailureCount) | OPT | P (hidden nodes, pylon) | {} | – |
| transport.overhead_bytes | int | OPT | T: payload size minus image size | 0 | Used by the planner. |

### J. Baseline and verification hints

| Key | Type | Level | Probe / M | Default | Validation |
|---|---|---|---|---|---|
| baseline.user_set | str | REC | P: UserSetSelector entries, UserSetDefault / DefaultUserSet | "Default" | Loaded before apply. An exception is the Basler MED ace, whose startup set is LightMicroscopy, not Default. |
| baseline.reset_loads_startup | bool | OPT | M | true | – |
| verify.test_pattern | {node, value} | OPT | P: TestPattern / TestImageSelector entries | – | Used by test R4 for a bit-exact unpacker check. |
| verify.expected_max_fps_full | float | OPT | P | – | – |
| verify.bench | array {id, question, status {pending, pass, fail, na}, value, date, by, test} | – | B | from the dialect | Items with status pending block only the scope that needs them. |
| verify.known_issues | array {id, firmware_range, effect, workaround, blocks enum {none, sync, record}} | OPT | M | [] | Matched against the probed firmware at every connect. |

---

## 3. Qualification levels

Each descriptor stores qualification **per scope** (`record`, `sync`) and **per firmware/route stamp**:

```toml
[qualification.record]
level = 3
units = ["40123456"]
firmware = "..."
route = "pylon 26.10.1"
date = "..."
evidence = ["evidence/2026-12-02_R.json"]
```

| Level | Name | Promotion test (all must pass) | What it allows |
|---|---|---|---|
| L0 | draft | File saved; may be invalid. | Editing only. |
| L1 | declared | Schema-valid. Lint has no errors. Every REC field is filled or set to "to_probe" (and every SYNC field, for the sync scope). Electrical fields carry a provenance ref. | Matching. Preview. (Recording needs L2; the per-connect read-only probe can promote to L2 automatically when it finds no conflict.) |
| L2 | probed | On a live unit: (1) a read-only probe; (2) an active probe with snapshot and restore. All probeable REC fields (and SYNC fields for the sync scope) agree with the declaration, or each conflict was resolved by the user (§4). The probe dump (JSON, every node with type, access, value, limits and enum entries) is stored as evidence. | Record scope: recording at any settings within the probed limits, with the banner "not yet qualified". |
| L3 | qualified | **Record battery R1–R8:** **Sync battery S1–S6** (needs a sync device or loopback wiring that the wizard shows from allowed_roles; tests that need unavailable wiring can be marked n/a only when the role is excluded from allowed_roles): | Record: no banner. Sync: synced groups, camera-primary and outputs. Only L3 sync-scope cameras may join a synced group. |
| L4 | field-tested | At least 3 recordings totalling ≥ 8 h, including one unattended run of ≥ 8 h. The `recorder check` and timing reports are clean on the qualified firmware. Evidence: recording ids and report hashes. | Badge only; nothing extra is unlocked. Built-in descriptors aim for L4. |

**Record battery R1–R8:**
- R1: apply and read back at 3 setting points (minimum exposure, maximum exposure capped at 1 s, and midpoint gain), every binning factor, and every pixel format the installed driver accepts (Mono8 only before plan Phase 2 (pixel formats); other declared formats are re-tested when the plan's Phase 2 pixel-format work ships).
- R2: lock_fixed returns 0 violations, and the probe found no unhandled `*Auto` node.
- R3: 120 s free run at the planned maximum (90 % of the resulting fps at the chosen geometry), with 0 frame_id gaps and 0 transport loss.
- R4: encode, verify and MD5 round trip for every declared pixel format the installed driver accepts (Mono8 only before Phase 2 (pixel formats)), bit-exact against the test pattern when available.
- R5: tick_hz measured against host monotonic time over 60 s, within ±500 ppm (Basler USB), and the counter wrap logic exercised on synthetic data.
- R6: 10 × stop/start and 2 × reopen; segment increments, and tick_reset is detected.
- R7: user unplugs the camera; removal is detected and reconnect works.
- R8: a host stall of 3 s; loss is detected, and the camera vs transport classification matches `frame_id_counts_internal_drops` (which this test sets).

**Sync battery S1–S6:**
- S1: hardware trigger at 3 rates including 95 % of the computed maximum triggered rate; frames = triggers.
- S2: overtrigger at 120 %. Missed triggers are detected through the event and/or counter and equal the sync-device count minus frames. This sets overlap, missed_behaviour and counts_ignored_edges.
- S3: exposure_out edges = frames. The input delay and exposure_out offset are measured with the sync device's timestamps.
- S4: TTL toggles on each TTL-capable line, in order to set line_status_latch and delay_frames.
- S5: CounterDuration set small, to set at_limit (wrap or stop).
- S6: timestamp latch point. Two exposures are triggered at a known trigger time; the timestamp shift relative to the trigger reveals start versus end of exposure.

**Demotion rules:**
- Firmware outside every qualified stamp ⇒ that unit runs at L2 for both scopes, and the app prompts to re-qualify.
- Route major-version change ⇒ the level is kept but marked "re-qualify recommended". Sync drops to L2 if a stream or event node name changed in the probe.
- An edit to any REC field ⇒ record drops to L1. An edit to any SYNC or electrical field ⇒ sync drops to L1.
- A matching known_issue with `blocks = sync` caps sync at L2.
- Imported descriptors: see §8.

---

## 4. Conflict policy (declared vs probed)

Each field belongs to a conflict class, set in the schema rather than chosen by the user.

| Class | Fields | Rule |
|---|---|---|
| **P – probeable fact** | enum lists, node names, ranges, sensor size, chunk set, line names | **The camera wins for this session.** The descriptor is never silently rewritten. Lists: if the probe is a superset, report info. If a declared item is missing, the result depends on its level: REC ⇒ block recording; SYNC ⇒ sync scope off for this camera; FEAT ⇒ that feature off with a warning. Numeric ranges: use the **intersection**. Sensor size, colour or dialect mismatch ⇒ treat as a non-match, return to matching, and report "descriptor does not describe this camera". |
| **M – manual-only fact** | electrical, declared tick, latch point, overlap behaviour, gain formula, counter semantics | **The declaration wins**, but runtime measurements may contradict it. If the measured tick differs from the declared one by more than 0.1 %, or a qualification measurement disagrees, the dependent scope is blocked and both values are shown. **Electrical values are never auto-replaced.** |
| **R – runtime invariant** | read-back, frame_id contiguity, tick vs host | These are checked every session, whatever the descriptor says (§10 fix 3). |
| **U – unit overlay** | bench-measured per-serial values, wiring notes, firmware | The overlay wins, but only for fields marked overlay-able. An overlay can never widen an electrical limit. |
| **Inheritance** | – | Child wins over parent. Lint warns when a child relaxes an electrical limit without a provenance ref. |

Mechanics:
- Every session writes `camera_model.resolved.toml` into the recording, with `conflicts = [{key, declared, probed, used, action}]`.
- The window offers "Accept camera values". This creates a new revision with `src=probe` provenance, demotes per §3 and shows a diff.
- During a recording nothing prompts: conflicts are logged and appear in the summary.

---

## 5. Matching and precedence

1. **Filter.** Keep every non-abstract descriptor where all of these hold: vendor (normalised) is equal; model is equal, or the glob matches; firmware is within range (when declared); the interface is in the list; the route is in the list (when declared); the serial is in the list (overlays only).
2. **Score** each candidate as a tuple compared lexicographically:
   `(serial_overlay, exact_model, glob_literal_chars, firmware_range_declared, firmware_range_narrowness, interfaces_constrained, source_rank[user=3, lab=2, builtin=1], qualification_level(record), revision)`.
3. **Pick** the highest-scoring model descriptor, then apply the matching unit overlay on top, if any.
4. **Exact tie** on the whole tuple ⇒ an ambiguity error lists both files, and the camera is used provisionally (§6) until the user resolves it. Lint at save time reports glob overlaps that would tie.
5. **Explain.** "Why this descriptor?" shows the candidates, their scores and the rejection reasons, for example "firmware 1907.x not in ≥1908".
6. **Source precedence.** A user descriptor overrides a built-in one at the same specificity. The UI shows a badge such as "overrides built-in rev 5 (L3)".
7. **Family globs.** Globs such as `a2A*um*` and `BFS-U3-*` match only when no more specific descriptor does. Their level is **capped at L2 (inferred)** for whatever model they catch, because a family glob is never qualified for an unseen model.

---

## 6. Unknown connected model

1. **Vendor lock.** If the camera's vendor differs from the session vendor, it is listed greyed out: "different vendor – start a new session".
2. **Hard reject** (shown with the reason, never openable):
   - Linescan (racer, racer 2) — permanent exclusion (plan §5.6);
   - embedded BCON/MIPI or GMSL interface, or Camera Link — permanent exclusion;
   - 3D/ToF multi-part output (blaze) — permanent exclusion;
   - no route can open the camera;
   - no Mono8 format (until Phase 2 (pixel formats));
   - the exposure node cannot be written;
   - an auto feature cannot be turned off.
3. **Family glob match** ⇒ "inferred". **Otherwise** the generic preset for the detected dialect is used ⇒ "provisional".
4. Both run the read-only probe automatically. The active probe runs only after the consent dialog (§9 step 2), on an idle camera that no recording or preview owns, and the state is restored afterwards. All probeable REC fields are filled from the probe.
5. **Provisional or inferred cameras may:**
   - preview;
   - record alone or in an *independent* multi-camera session, free run, with no trigger or output roles.

   They may not join synced groups, use camera-primary, or take any line role. Every line role needs electrical data, and the app never guesses it.
6. **Banner:** "Unqualified model <model> – Add to library". The recording metadata says `descriptor.level = "provisional"`, and the summary lists which audits were unavailable.
7. **One-click "Add this model…"** opens the library window with the probe already loaded (§9). The resulting draft is saved to the user library.

---

## 7. Same-vendor multi-model session checks

The session vendor is a session property: one vendor per session. Each camera uses the driver route its descriptor needs (plan §5.2), so models that need different routes of the same vendor can still share a session. Every camera resolves its own descriptor, so no model facts are module-global (this replaces v5.4's L127–152 constants and the single `timestamp_frequency`).

Preflight per session, in the Setup wizard and in `recorder record --profile`:

| Check | Rule | Outcome |
|---|---|---|
| Descriptor level | Independent cameras: at least L2, or provisional/inferred. Synced or clock-shared group: every member at L3 sync scope for its roles (S1–S3 suffice for trigger_in/exposure_out). | Block or downgrade the group. |
| Pixel formats | Each camera may use its own format. Bytes per pixel, ffmpeg pix_fmt, PSNR peak and FramePool slot size are computed per camera. The encoder budget is summed across cameras. | Planner error if the budget is exceeded. |
| Tick rates | Each camera keeps its own tick_hz. Alignment is done in seconds. A synced-group member with tick_hz=None is aligned by host time only, and the group is labelled "partially camera-timed". | Warn. Block only if the user policy requires camera time. |
| Latch point | Mixed exposure_start / exposure_end ⇒ a per-camera correction of ± exposure_us is applied in `align`. Any "unknown" ⇒ a skew warning bounded by the largest exposure. | Warn and record. |
| Input delay skew | Over the trigger_in lines: skew = max(delay_max) − min(delay_min), for rising and falling edges separately. It must be ≤ the group tolerance, by default min(100 µs, 1 % of the frame period). For example, ace 2 opto falling-edge delay is 19–28 µs while GPIO is under 1 µs. | Suggest a delay compensation (TriggerDelay, if present) or another line. Warn above tolerance and block above 10× tolerance. |
| Triggered rate | Group rate × 1.05 must be ≤ min over members of the maximum triggered rate (from overlap, readout_us and exposure). | Block. |
| Activation | The sync protocol's edge (e.g. AnyEdge for toggle-per-frame) must be in every member's activations. | Block, or switch the protocol. |
| Frame index source | Each member needs a frame index source. Wrap widths come from frame_id_bits / block_id_bits. | Info in the summary. |
| Loss check 2 | Per member: event, counter-in-chunk or polled counter. The weakest member sets the group label "exact / bounded / unaudited". | Info. |
| Electrical, shared trigger net | Driver V_high must be ≥ max(in.v_high_min) and ≤ min(in.v_abs_max) over every input on the net. For example, 5 V is refused if a BFS Line3 or a dart LVTTL input is on the net. Total opto current must be within the driver's limit. | Block, with a buffer or breakout suggestion. |
| Electrical, outputs | Exposure-out pull-up voltage must be within out.pullup range and the MCU input tolerance. In camera-primary mode, the fan-out current must be ≤ out.i_max_ma. | Block. |
| Bandwidth | Per camera: W × H × Bpp × fps + overhead, grouped by USB controller or NIC (USB3 Gen1 ≈ 380 MB/s; GigE 1 Gb ≈ 110 MB/s at 90 %). Where `transport.link.limit_node` exists, set per-camera limits that sum within the budget; otherwise warn. A camera whose `affects_readout` is true gets the triggered-rate check recomputed. Mixed USB and GigE use separate planners. | Block above 100 %, warn above 85 %. |
| Buffers and RAM | Sum of target_bytes plus FramePool ≤ the RAM policy. | Block. |
| Clock-shared mode | Every member needs a trigger_in role on the shared sync-device net (plan §6.7) and L3 sync scope for that role; the same electrical and activation checks as a synced group apply. PTP is not used in v6. | Block or exclude. |
| Firmware | Same model with different firmware ⇒ info. A known_issue matching any member's firmware is shown. | Info or block per the issue. |
| Rolling shutter | A member with a rolling shutter used as an exposure_out reference needs exposure_active_mode=AllPixels. | Block the role. |

The wizard shows a **compatibility matrix**: rows are cameras, columns are the checks above, and each cell is green, amber or red with a tooltip explaining why.

---

## 8. File format, location, sharing and versioning

**Format: TOML.**
- Reading uses `tomllib` on Python 3.11+ and the `tomli` backport on 3.10 (MIT).
- Writing uses `tomlkit` (MIT), which preserves user comments and ordering.
- Validation uses a pydantic v2 model (MIT). The generated JSON Schema is shipped so editors can validate TOML (Taplo / VS Code). All three dependencies are MIT, which is compatible with any permissive licence for our code and with the LGPL/GPL components in plan §10.6 and [LICENSING.md](../LICENSING.md).

**Locations, in precedence order: user > lab > built-in.**
- **Built-in:** `src/<pkg>/resources/camera_models/{basler,flir}/*.toml`, `_dialect/*.toml` and `_family/*.toml`. They are read-only, loaded with `importlib.resources`, and have their evidence in `…/<id>.evidence/`.
- **User:** `platformdirs.user_data_dir(<pkg>)/camera_models/` (plus `units/` for serial overlays).
- **Lab share (optional):** the setting `camera_library_paths = ["\\\\server\\lab\\camera_models"]`. It is read-only, cached locally, and the app still works if it is offline.

**Export.**
- `.camdesc.zip` contains the descriptor TOML, the evidence (probe dump JSON, qualification reports) and `manifest.json` with sha256 of every file, the app version, the schema version, and an optional signer name.
- Exporting a single plain `.toml` is also allowed (no evidence; level capped at L1 on import).

**Import.**
- The schema is validated and a diff is shown against any existing descriptor with the same id. Nothing is ever overwritten silently; the user chooses "replace", "save as new id" or "save as unit overlay".
- Imported record-scope L3/L4 is kept as "qualified elsewhere" when the evidence hashes verify **and** the local firmware matches a stamp.
- Imported **sync scope is capped at L2** until the local sync tests for the roles in use pass (S1–S3 for trigger_in/exposure_out, S4–S6 for TTL roles and the exact audit), because sync quality depends on local wiring.

**Sharing upstream.**
- A GitHub PR adds the file to the built-in library.
- CI runs: schema validation; lint (overlapping globs, unhandled autos, missing provenance refs on electrical fields); and a **replay conformance run**, in which the fake driver is built from the stored probe dump and the driver conformance suite (plan §5.2) runs against it.
- L3 and above need an evidence file.

**Versioning.**
- `schema_version` is an integer major version. A reader accepts up to its supported major. A newer major is refused with the message "update the app"; an older one goes through a chained migration (`migrate_1_to_2`), and the original is kept as `.bak`.
- Unknown keys within the same major are preserved and produce a warning. Extensions use an `x_` prefix.
- `revision` is incremented on every save.
- `content_hash` is the sha256 of the canonical JSON of the *resolved* descriptor, excluding meta, provenance and qualification.
- Every recording stores the id, revision, content_hash, level per scope, and the full resolved TOML.

---

## 9. The "Camera model library" window (Qt)

**Where it opens:**
- Setup → Cameras → "Model library…";
- the unknown-model banner;
- `recorder models` on the CLI (list, probe, validate, qualify, export, import) for headless use (`recorder` is the console script; plan §10.1).

**Layout:**
```
┌ Camera model library ─────────────────────────────────────────────────────────────┐
│ [Probe connected camera ▾] [Validate] [Qualify…] [Save] [Export] [Import] [Duplicate]│
├───────────────┬─────────────────────────────────────────────┬─────────────────────┤
│ Library tree  │ Use: [x] Record  [ ] Trigger/sync  [ ] TTL & outputs                │
│ ▸ Basler      │ Show: (•) Needs attention  ( ) Required for my use  ( ) All fields  │
│   ▸ ace 2     │ ─────────────────────────────────────────── │ Issues (3)          │
│     a2A2048…  │ ▾ Timing & metadata                  1 open │ ✖ tick_hz missing   │
│      L3 ●REC  │   tick_hz  [1e9      ] Hz  datasheet ✔      │ ⚠ latch unknown     │
│      L3 ●SYNC │ ▾ I/O lines                          2 open │ ⚠ Line3 in.v_abs_max│
│   ▸ ace classic│   Line1 opto_in  v_abs_max [30] V  ⓘ  src…  │                     │
│ ▸ FLIR        │   …                                         │ Qualification       │
│   ▸ Blackfly S│ (sections collapse when complete)           │ L1 ▸ L2 ▸ L3 ▸ L4   │
│ [+ New model] │                                             │ R ●●●○  S ●○○○       │
└───────────────┴─────────────────────────────────────────────┴─────────────────────┘
```

**Field rows** show:
- the value editor, typed to the field (enum dropdowns are filled from the probe);
- the unit;
- a source chip: probed, datasheet, bench, user, inherited or default;
- a status icon: ok, missing, conflict, unverified or pending bench;
- an ⓘ with the "why it matters" text and a datasheet link from meta;
- a "use camera value" action on conflicts.

**Workflow ("New model" or "Add this model" runs it as a guided stepper; the editor shows the same steps as sections):**
1. **Pick the source.** Either a connected camera (only the session vendor's idle cameras are offered; a camera in preview asks to stop the preview) or offline "from datasheet". Also choose "start from similar" (copies a descriptor and clears its probe facts) or a dialect preset.
2. **Probe.** The read-only tier runs automatically. The active tier needs one consent dialog listing what will be written: binning, ROI, chunk enable, a 1-frame test grab and a short free run. A snapshot is taken first (feature dump plus the user-set baseline), and afterwards the baseline is reloaded and compared with the snapshot. The progress list shows each step.
3. **Auto-fill review.** Probed fields are collapsed as "N fields filled from camera ✔"; only conflicts and surprises are expanded, for example "unhandled auto: BslLightControl" or "Mono12Packed and Mono12p both present".
4. **Manual-only fields.** Only those required by the **Use** checkboxes are shown. Record scope needs essentially none for a known dialect; the tick is inherited with datasheet provenance. Trigger/sync shows the line table, with electrical presets selectable from built-in line-type templates such as "ace 2 GPIO", "Basler opto in", "BFS cased Line3 (3.6 V max)" or "dart LVTTL". Each still needs a datasheet ref or an "I checked the datasheet" tick plus the URL.
5. **Validate.** Live lint runs as the user types; the Validate button gives the full report. Errors block Save above L0.
6. **Qualify.** Shows the R and S tests with their prerequisites and wiring diagrams generated from allowed_roles, plus a "Run" button per test and for the whole battery. Results and evidence are saved; bench items are filled automatically from S2–S6.
7. **Save.** Goes to the user library with a revision note, and shows a diff against the previous revision or the built-in.

**Keeping it simple:**
- The default filter "Needs attention" shows only fields that are required for the ticked scopes *and* are missing, conflicting or unverified.
- Complete sections collapse to one green line.
- "All fields" is opt-in.
- The main GUI never shows descriptor details, only a level badge next to each camera and the issues list in Setup.

---

## 10. Self-critique: five weakest points and their fixes

1. **Too many fields; users will not fill ~100 of them, and static levels over-require.**
   **Fix:**
   - Requirements are **scope-gated**: SYNC and FEAT fields are required only for ticked uses or enabled features.
   - **Dialect presets and family globs** supply almost everything through `inherits`.
   - Every probeable field is auto-filled.

   The result is 0 manual fields for record scope on a2A2048 or BFS-16S2M, and for sync scope only the electrical values of the lines actually assigned a role. The unassigned lines can stay empty, with their roles disabled.

2. **Probing changes the camera (writes, test grabs) and could disturb a live setup. Wrong electrical data could damage hardware.**
   **Fix:**
   - Two tiers: read-only (automatic) and active (consent, idle cameras only, never while any session owns the device), with snapshot, restore and verify.
   - Electrical values are **never probed or guessed**.
   - Every sync-device output level is chosen as min(in.v_abs_max) over every input on that net. With an input lacking data, the net's roles stay disabled.
   - The breakout board or buffer is suggested whenever a mismatch exists.

3. **Trust: a shared or imported descriptor with a wrong tick, latch point or gain formula would corrupt timing silently.**
   **Fix:** class-R **runtime invariants that do not trust the descriptor**, run every session:
   - tick vs host monotonic over the first 10 s, blocking sync above 0.1 %;
   - read-back of every applied setting;
   - frame_id contiguity cross-checked with BlockID;
   - chunk presence on the first frame.

   In addition, imports need evidence hashes, sync scope must be re-qualified locally, and the recording stores the content_hash and level so a bad descriptor can be traced afterwards.

4. **Matching ambiguity:** overlapping globs, odd firmware strings, user vs built-in surprises, and the BFS cased vs -BD2 trap on the same line numbers.
   **Fix:**
   - Deterministic specificity tuple; ties are an error, never a silent pick.
   - Overlap lint at save.
   - Vendor-specific firmware parsers, with exact-string fallback.
   - Family globs are capped at L2.
   - Lint error when a glob would catch both `BFS-U3-*` and `*-BD2` while declaring electrical data (the BD2 descriptor must be separate).
   - A "Why this descriptor?" panel.

5. **Schema/driver drift:** a descriptor can declare things the driver cannot do (free-form node names, gain formulas, packing layouts), and route facts were mixed into model facts.
   **Fix:**
   - A **closed logical vocabulary** and **closed enums** for every behaviour the driver must implement (gain kinds, packing kinds, overlap kinds, frame_id sources).
   - Validation checks each value against the installed driver's adapter registry.
   - Custom node names are allowed only for read or snapshot use, never for control.
   - Route facts moved to code route profiles.
   - Each stored probe dump is a replayable fixture, so CI runs the driver conformance suite against every built-in descriptor.
   - A firmware or route change triggers a re-probe and demotion (§3).

---

## 11. Worked example: Basler a2A2048-114umBAS

```toml
schema = "camdesc"
schema_version = 1
id = "basler/a2A2048-114umBAS"
revision = 1
inherits = "basler/_dialect/ace2-usb"     # names: ExposureTime, Gain(dB), AcquisitionFrameRate(+Enable),
                                          # BslResultingAcquisitionFrameRate|ResultingFrameRate, FrameStart/FrameBurstStart,
                                          # ChunkFrameID, BslChunkTimestampValue|ChunkTimestamp, counters stop at CounterDuration
[meta]
title = "Basler ace 2 R Basic a2A2048-114umBAS (USB3, mono)"
datasheet_urls = ["https://docs.baslerweb.com/timestamp", "https://docs.baslerweb.com/data-chunks"]
notes = "Owner's reference camera; v5.4 behaviour is the baseline."

[match]
vendor = "basler"
model = "a2A2048-114umBAS"
interfaces = ["usb3"]
routes = ["pylon", "gentl"]

[identity]
family = "ace2"
dialect = "basler.ace2"
scan_type = "areascan"
color = "mono"
shutter = "global"

[sensor]
width_px = 2064            # v5.4 SENSOR_WIDTH (WidthMax at bin 1)
height_px = 1552
[roi]
width_inc = "to_probe"; height_inc = "to_probe"; offset_x_inc = "to_probe"; offset_y_inc = "to_probe"
write_order = ["OffsetX=0", "OffsetY=0", "Width", "Height", "OffsetX", "OffsetY"]

[[binning.stages]]
selector = "Sensor"
factors_h = "to_probe"; factors_v = "to_probe"; modes = ["average", "sum"]; speed_gain = "unknown"; applies = "mono"
[[binning.stages]]
selector = "Region1"
factors_h = [1, 2, 4]; factors_v = [1, 2, 4]; modes = ["average", "sum"]; speed_gain = "unknown"; applies = "mono"
[binning]
coerce = { "3" = 2 }       # v5.4 comment L139: 3 silently becomes 2
mode_names = { average = "Average", sum = "Sum" }

[[pixel.formats]]
pfnc = "Mono8";  vendor_name = "Mono8";  container_bits = 8;  significant_bits = 8;  packing = "none";     ffmpeg_pix_fmt = "gray"
[[pixel.formats]]
pfnc = "Mono12p"; vendor_name = "Mono12p"; container_bits = 16; significant_bits = 12; packing = "pfnc_lsb"; ffmpeg_pix_fmt = "gray12le"
# Mono10/Mono10p/Mono12: confirmed or removed by the probe ("to_probe" until the first L2 run)

[timing]
tick_hz = 1.0e9
tick_source = "declared"   # USB/ace 2 expose no tick-frequency node
timestamp_bits = 64
latch_point = "selectable" # BslChunkTimestampSelector
latch_nodes = { latch = "TimestampLatch", value = "TimestampLatchValue" }
ptp = { available = false }

[metadata]
frame_id_source = "chunk_frame_id"
frame_id_bits = 64
frame_id_counts_internal_drops = "yes"   # measured for v5.4 (L4764-4767); re-confirmed by R8
line_status_latch = "unknown"            # S4
crc_kind = "sdk_check"
[metadata.chunks]
timestamp     = { selector = "Timestamp",     data_node = "ChunkTimestamp" }
frame_id      = { selector = "FrameID",       data_node = "ChunkFrameID" }
exposure_time = { selector = "ExposureTime",  data_node = "ChunkExposureTime" }
gain          = { selector = "Gain",          data_node = "ChunkGain" }
crc           = { selector = "PayloadCRC16",  data_node = "ChunkPayloadCRC16" }
line_status   = { selector = "LineStatusAll", data_node = "ChunkLineStatusAll" }
counter_value = { selector = "CounterValue",  data_node = "ChunkCounterValue" }   # Basler pages contradict: bench

[controls]
exposure = { min_us = 21.0, max_us = "to_probe", inc_us = "to_probe" }
gain = { kind = "db", min = 0.0, max = "to_probe", analog_max_db = 24.0 }
frame_rate = { present = true, enable_type = "bool", max_full_mono8 = 114.0 }
[defaults]
exposure_us = 10000; gain_db = 0.0; fps = 30

[processing]
autos_off = [ { node = "ExposureAuto", off_value = "Off" }, { node = "GainAuto", off_value = "Off" } ]
neutral = [ { node = "LUTEnable", value = false }, { node = "Gamma", value = 1.0, tol = 1e-3 },
            { node = "BslBrightness", value = 0.0, tol = 1e-3 }, { node = "BslContrast", value = 0.0, tol = 1e-3 },
            { node = "DigitalShift", value = 0 } ]

[[io.lines]]
name = "Line1"; direction = "in"; kind = "opto_in"; shared_with = "none"
in = { v_high_min = 2.2, i_min_ma = 5.0, delay_rise_us = [4.5, 7.5], delay_fall_us = [19.0, 28.0], v_abs_max = "to_fill" }
allowed_roles = ["trigger_in", "ttl_in", "barcode_in"]
[[io.lines]]
name = "Line2"; direction = "inout"; kind = "gpio_open_collector"; shared_with = "none"
in  = { v_low_max = 0.8, v_high_min = 2.0, delay_rise_us = [0.0, 1.0], delay_fall_us = [0.0, 1.0], v_abs_max = "to_fill" }
out = { type = "open_collector", pullup_v_min = 3.3, pullup_v_max = 24.0, i_max_ma = 50.0, internal_pullup_ohm = 650 }
line_sources = { exposure_out = "ExposureActive", frame_wait_out = "FrameTriggerWait", user_out = "UserOutput1" }
allowed_roles = ["trigger_in", "ttl_in", "barcode_in", "exposure_out", "frame_wait_out", "primary_trigger_out", "user_out"]
[[io.lines]]
name = "Line3"   # identical to Line2 except line_sources.user_out = "UserOutput2"
direction = "inout"; kind = "gpio_open_collector"; shared_with = "none"
in  = { v_low_max = 0.8, v_high_min = 2.0, delay_rise_us = [0.0, 1.0], delay_fall_us = [0.0, 1.0], v_abs_max = "to_fill" }
out = { type = "open_collector", pullup_v_min = 3.3, pullup_v_max = 24.0, i_max_ma = 50.0, internal_pullup_ohm = 650 }
line_sources = { exposure_out = "ExposureActive", frame_wait_out = "FrameTriggerWait", user_out = "UserOutput2" }
allowed_roles = ["trigger_in", "ttl_in", "barcode_in", "exposure_out", "frame_wait_out", "primary_trigger_out", "user_out"]

[trigger]
frame_selector = "FrameStart"; burst_selector = "FrameBurstStart"
activations = ["RisingEdge", "FallingEdge", "AnyEdge", "LevelHigh", "LevelLow"]
overlap = "always"
missed_behaviour = "ignored_event"
[counters]
at_limit = "stop"
counts_ignored_edges = "unknown"   # §16 bench item; set by S2
[events.map]
trigger_missed = "FrameTriggerMissed"; frame_start = "FrameStart"; exposure_end = "ExposureEnd"
buffer_overrun = "FrameBufferOverrun"; event_overrun = "Overrun"; temperature = "TemperatureStatusChanged"

[transport]
link = { limit_node = "DeviceLinkThroughputLimit", mode_node = "DeviceLinkThroughputLimitMode", affects_readout = false }
buffers = { min_count = 50, max_count = 600, target_bytes = 268435456, handling_mode = "OldestFirst" }
loss_counters = { missed = "Statistic_Missed_Frame_Count", failed = "Statistic_Failed_Buffer_Count", resync = "Statistic_Resynchronization_Count" }
device_error_counters = { dropped_blocks = "BsliTransferDroppedBlockCount", usb_link = "BsliNumUsbLnkErrors", usb_phy = "BsliNumUsbPhyErrors" }

[baseline]
user_set = "Default"

[[verify.bench]]
id = "counter_value_chunk"; question = "Is ChunkCounterValue present and does it count ignored edges?"; status = "pending"; test = "S2"
[[verify.bench]]
id = "line_status_latch"; question = "Is LineStatusAll latched at exposure start or end?"; status = "pending"; test = "S4"

[provenance]
"timing.tick_hz" = { src = "datasheet", ref = "https://docs.baslerweb.com/timestamp" }
"io.lines.0.in" = { src = "datasheet", ref = "UPGRADE_PLAN §3.1 (Basler a2A2048 I/O spec)" }
"metadata.frame_id_counts_internal_drops" = { src = "bench", ref = "basler_ir_recorder.py L4764-4767" }
"binning.coerce" = { src = "bench", ref = "basler_ir_recorder.py L139" }
```

`in.v_abs_max` is deliberately left as "to_fill". The research gives safe ranges of 0–24 V and 30 V absolute for ace opto/GPIO generally, not a confirmed value for this model. Until it is filled from the a2A page, no input role is offered: this is the §10 fix 2 rule working on our own camera.

## 12. Worked example: FLIR Blackfly S BFS-U3-16S2M (cased)

```toml
schema = "camdesc"
schema_version = 1
id = "flir/BFS-U3-16S2M"
revision = 1
inherits = "flir/_dialect/sfnc2-usb"   # AcquisitionFrameRateEnable(bool), AcquisitionResultingFrameRate,
                                       # TimestampIncrement, ChunkFrameID, TriggerOverlap, GammaEnable, SharpeningEnable
[meta]
title = "Teledyne FLIR Blackfly S BFS-U3-16S2M (USB3, mono, cased)"
notes = "Cased housing. The -BD2 board-level variant has different line electrics: separate descriptor."

[match]
vendor = "flir"
model = "BFS-U3-16S2M"           # exact: never a glob that could catch BFS-U3-16S2M-BD2
interfaces = ["usb3"]
routes = ["pyspin", "gentl"]

[identity]
family = "bfs"; dialect = "flir.sfnc2"; scan_type = "areascan"; color = "mono"; shutter = "global"
sensor_name = "Sony IMX273"

[sensor]
width_px = 1440; height_px = 1080; pixel_size_um = 3.45
[[binning.stages]]
selector = "All";    factors_h = "to_probe"; factors_v = "to_probe"; modes = ["average", "sum"]; speed_gain = "unknown"; applies = "mono"
[[binning.stages]]
selector = "Sensor"; factors_h = "to_probe"; factors_v = "to_probe"; modes = ["average", "sum"]; speed_gain = "unknown"; applies = "mono"
[[binning.stages]]
selector = "ISP";    factors_h = "to_probe"; factors_v = "to_probe"; modes = ["average", "sum"]; speed_gain = "no";      applies = "mono"
[binning]
mode_names = { average = "Average", sum = "Additive" }

[[pixel.formats]]
pfnc = "Mono8";   vendor_name = "Mono8";        container_bits = 8;  significant_bits = 8;  packing = "none";       ffmpeg_pix_fmt = "gray"
[[pixel.formats]]
pfnc = "Mono12p"; vendor_name = "Mono12p";      container_bits = 16; significant_bits = 12; packing = "pfnc_lsb";   ffmpeg_pix_fmt = "gray12le"
[[pixel.formats]]
pfnc = "Mono12Packed"; vendor_name = "Mono12Packed"; container_bits = 16; significant_bits = 12; packing = "gev_packed"; ffmpeg_pix_fmt = "gray12le"   # different bit layout
[[pixel.formats]]
pfnc = "Mono16";  vendor_name = "Mono16";       container_bits = 16; significant_bits = 12; packing = "none";       ffmpeg_pix_fmt = "gray16le"
[pixel]
adc_bit_depths = "to_probe"    # AdcBitDepth enum; significant_bits capped by the selected ADC depth

[timing]
tick_hz = "to_probe"; tick_source = "increment"   # 1e9 / TimestampIncrement
timestamp_bits = 64
latch_point = "unknown"                           # not documented outside Forge: S6
latch_nodes = { latch = "TimestampLatch", value = "TimestampLatchValue" }   # no TimestampReset documented on BFS
ptp = { available = false }

[metadata]
frame_id_source = "chunk_frame_id"
frame_id_bits = "to_probe"
frame_id_counts_internal_drops = "unknown"        # R8
line_status_latch = "exposure_end"                # only if the ExposureEndLineStatusAll chunk is present (firmware-dependent)
crc_kind = "chunk_value_only"                     # PySpin has no CheckCRC
chunks_locked_during_acquisition = true
[metadata.chunks]
timestamp     = { selector = "Timestamp",    data_node = "ChunkTimestamp" }
frame_id      = { selector = "FrameID",      data_node = "ChunkFrameID" }
exposure_time = { selector = "ExposureTime", data_node = "ChunkExposureTime" }
gain          = { selector = "Gain",         data_node = "ChunkGain" }
crc           = { selector = "CRC",          data_node = "ChunkCRC" }
line_status   = { selector = "ExposureEndLineStatusAll", data_node = "ChunkExposureEndLineStatusAll" }  # probe decides
# no counter chunk on any FLIR family: loss check 2 polls CounterValue

[controls]
exposure = { min_us = "to_probe", max_us = "to_probe" }
gain = { kind = "db", min = "to_probe", max = "to_probe" }
frame_rate = { present = true, enable_type = "bool", max_full_mono8 = "to_probe" }

[processing]
autos_off = [ { node = "ExposureAuto", off_value = "Off" }, { node = "GainAuto", off_value = "Off" },
              { node = "BlackLevelAuto", off_value = "Off" } ]
neutral = [ { node = "GammaEnable", value = false }, { node = "SharpeningEnable", value = false },
            { node = "LUTEnable", value = false } ]
observe = ["DefectCorrectStaticEnable"]

[[io.lines]]
name = "Line0"; direction = "in"; kind = "opto_in"; shared_with = "none"
in = { v_high_min = 2.6, v_abs_max = 30.0, i_min_ma = 3.5, i_max_ma = 7.0, delay_rise_us = [0.0, 18.0], delay_fall_us = [0.0, 9.0] }
allowed_roles = ["trigger_in", "ttl_in", "barcode_in"]
[[io.lines]]
name = "Line1"; direction = "out"; kind = "opto_out"; shared_with = "none"
out = { type = "open_collector", pullup_v_max = 24.0, i_max_ma = 25.0 }
line_sources = { exposure_out = "ExposureActive", user_out = "UserOutput1" }
allowed_roles = ["exposure_out", "primary_trigger_out", "user_out"]
[[io.lines]]
name = "Line2"; direction = "inout"; kind = "gpio_open_drain"; shared_with = "vout"   # VOUT 3.3 V / 120 mA on the same pin
power_enable_node = "V3_3Enable"
allowed_roles = ["ttl_in", "exposure_out", "user_out"]     # warning shown: VOUT and GPIO are exclusive
in = { v_abs_max = "to_fill" }
[[io.lines]]
name = "Line3"; direction = "in"; kind = "nonisolated_in"; shared_with = "vaux"
in = { v_high_min = 2.6, v_abs_max = 3.6 }      # never from a 5 V Arduino
allowed_roles = ["ttl_in"]
[io]
exposure_active_mode = "to_probe"

[trigger]
frame_selector = "FrameStart"; burst_selector = "FrameBurstStart"
activations = ["RisingEdge", "FallingEdge", "AnyEdge", "LevelHigh", "LevelLow"]
overlap = "configurable"
overlap_node = { node = "TriggerOverlap", values = ["Off", "ReadOut", "PreviousFrame"] }   # PreviousFrame: S2
missed_behaviour = "ignored_silent"    # no trigger-missed event documented: S2 verifies detection by counter polling
[counters]
value_readable = true; in_chunk = false; bits = "to_probe"; at_limit = "unknown"; counts_ignored_edges = "unknown"
[events.map]
exposure_end = "ExposureEnd"           # trigger_missed intentionally absent

[transport]
link = { limit_node = "DeviceLinkThroughputLimit", affects_readout = false }
buffers = { min_count = 50, target_bytes = 268435456, handling_mode = "OldestFirst" }   # StreamBufferCountMode=Manual
loss_counters = { dropped = "StreamDroppedFrameCount", lost = "StreamLostFrameCount", incomplete = "StreamIncompleteFrameCount" }  # pyspin route names

[baseline]
user_set = "Default"   # BFS saves only UserSetFeatureSelector features; snapshot is a full feature dump

[[verify.known_issues]]
id = "BFS-chunk-linestatus-fw"
firmware_range = "to_fill"
effect = "ExposureEndLineStatusAll chunk only on later firmware for 04S2/16S2"
workaround = "update firmware or use polled TTL"
blocks = "none"
[[verify.bench]]
id = "trigger_overlap_previousframe"; question = "Behaviour of TriggerOverlap=PreviousFrame"; status = "pending"; test = "S2"

[provenance]
"io.lines.0.in" = { src = "datasheet", ref = "FLIR BFS-U3 cased InputOutputControl page (family; confirm for 16S2M)" }
"io.lines.3.in" = { src = "datasheet", ref = "UPGRADE_PLAN §3.2 / §6.8" }
"sensor" = { src = "datasheet" }
```

What these two descriptors give in a **same-vendor** session:
- These two cannot share a session: a2A2048 with BFS is refused by the vendor lock.
- Two Basler models (for example a2A2048 and an acA1920-40gm) **can** share a session. §7 would then flag:
  - the 125 MHz vs 1 GHz tick (handled per camera);
  - USB vs GigE (separate bandwidth planners);
  - the Framecounter vs FrameID frame index source;
  - the GainRaw formula, which must be declared or gain_db is None;
  - opto vs GPIO input delay skew, if they share a trigger net.
