"""RecordingSession and the RAW chunk writer: RAW first, fsynced, metadata + MD5 per frame (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import logging.handlers
import os
import queue
import shutil
import threading
import time
import traceback
from dataclasses import asdict, dataclass, field
from pathlib import Path

from camrec.core.config import (
    ACTIVE_MARKER,
    APP_NAME,
    CODECS,
    CSV_FLUSH_INTERVAL_S,
    CSV_HEADER,
    DEFAULT_CODEC,
    DISK_CHECK_INTERVAL_S,
    DISK_RESERVE_BYTES,
    FSYNC_INTERVAL_S,
    STAGING_DIRNAME,
    WRITER_GIVE_UP_AFTER_STOP_S,
)
from camrec.core.frames import _END, EventItem, FramePacket, RecStats, SegmentBreak
from camrec.core.jobs import ChunkJob
from camrec.core.log import RL, log
from camrec.core.pixels import spec as pixel_spec
from camrec.core.pool import AppendFile, FramePool
from camrec.core.schemas import stamp
from camrec.core.util import atomic_write_json, csv_line, gb, host_ns, is_disk_full_error, mib, utc_iso_ns
from camrec.platform.compat import IS_WINDOWS, THREAD_PRIORITY_ABOVE_NORMAL, win_set_thread_priority

# ---------------------------------------------------------------------------
# Recording session + RAW writer
# ---------------------------------------------------------------------------

class RecordingSession:
    def __init__(self, root: Path, width: int, height: int, fps: float,
                 chunk_minutes: float, max_duration_s: float, pool: FramePool,
                 camera_info: dict, settings: dict,
                 codec: str = DEFAULT_CODEC, preset: str = "", crf: float | None = None,
                 encoder: str = ""):
        self.root = Path(root)
        self.codec = codec
        self.preset = preset
        self.crf = crf
        self.encoder = encoder or CODECS[codec]["lib"]
        self.staging = self.root / STAGING_DIRNAME
        self.width = width
        self.height = height
        self.shape = pool.shape
        self.frame_bytes = pool.frame_bytes
        self.pixel_format = str(settings.get("pixel_format") or "Mono8")
        self.pixel_spec = pixel_spec(self.pixel_format)
        self.fps = fps
        self.chunk_minutes = chunk_minutes
        self.frames_per_chunk = max(1, int(round(chunk_minutes * 60 * fps)))
        self.max_ns = int(max_duration_s * 1e9)
        self.pool = pool
        self.camera_info = camera_info
        self.settings = settings

        # Camera tick frequency and the camera-tick -> real-world-time anchors.
        # One anchor per segment: a camera reconnect restarts the camera's tick
        # counter, so a segment is the longest stretch over which the camera
        # clock is continuous. Written by the writer thread only, and copied
        # into every chunk info JSON + recording_summary.json so the timing
        # report can redo the mapping without the program.
        try:
            self.timestamp_frequency = float(camera_info.get("timestamp_tick_frequency_hz") or 0) or None
        except (TypeError, ValueError):
            self.timestamp_frequency = None
        self.anchors: dict[int, dict] = {}

        self.q = queue.SimpleQueue()          # frames, events, segment breaks, _END
        self.accepting = True
        self.finished = threading.Event()
        self.start_mono_ns = host_ns()
        self.start_system_ns = time.time_ns()
        self.stop_reason = None
        self.writer_state = "ok"
        self.writer = None
        self.log_handler = None
        self.stats = RecStats()
        self.stats_lock = threading.Lock()
        # camrec (Task 6): the OS lock held on raw_staging/.recording_active for the whole recording
        # (released just before the marker is removed), and a callable(summary) -> dict whose keys the
        # writer merges into recording_summary.json (the Controller's contract fields).
        self.active_lock = None
        self.summary_extra = None
        self.owns_pool = True

    def snapshot(self) -> RecStats:
        with self.stats_lock:
            return RecStats(**asdict(self.stats))


@dataclass
class _OpenChunk:
    index: int
    stem: str
    raw: AppendFile
    csv: AppendFile
    raw_path: Path
    csv_path: Path
    info_path: Path
    info: dict
    segment: int
    frames: int = 0
    rows: list = field(default_factory=list)
    rows_written: int = 0
    end_received_index: int | None = None
    end_block_id: int | None = None
    end_frame_id: int | None = None
    end_system_ns: int | None = None


class RawChunkWriter:
    """Writes every frame to disk the moment it arrives.

    Chunks are rotated by frame count. Each chunk gets an info JSON at
    *open* time (so a crash still leaves the geometry), a metadata CSV with
    a per-frame MD5, and is handed to the encoder when closed."""

    def __init__(self, session: RecordingSession, encoder, post_event, stop_cb):
        self.s = session
        self.encoder = encoder
        self.post = post_event
        self.stop_cb = stop_cb
        self.chunk: _OpenChunk | None = None
        self.next_index = 0
        self.segment = 0
        self.thread = None
        self.events_f = None
        self.give_up = False
        self._no_cam_clock_logged = False
        now = time.monotonic()
        self._last_csv_flush = now
        self._last_fsync = now
        self._last_disk_check = 0.0
        self._fps_t0 = time.perf_counter()
        self._fps_n = 0

    def start(self):
        # Not a daemon: interpreter exit waits for queued frames to be written.
        self.thread = threading.Thread(target=self._run, name="RawWriter", daemon=False)
        self.thread.start()

    # ---------------- main loop ----------------------------------------------

    def _run(self):
        win_set_thread_priority(THREAD_PRIORITY_ABOVE_NORMAL)
        s = self.s
        crashed = False
        try:
            try:
                self._open_events_file()
            except OSError as exc:
                log.error(f"events.csv could not be opened ({exc}); events go to recording.log only.")
            while True:
                try:
                    item = s.q.get(timeout=0.5)
                except queue.Empty:
                    self._periodic()
                    continue
                if item is _END:
                    break
                if isinstance(item, FramePacket):
                    self._handle_frame(item)
                elif isinstance(item, EventItem):
                    self._write_event(item)
                elif isinstance(item, SegmentBreak):
                    self._write_event(EventItem("camera_lost", item.reason))
                    self._close_chunk(f"camera lost: {item.reason}")
                    self.segment += 1
                self._periodic()
        except Exception:
            crashed = True
            log.critical(
                "RAW WRITER CRASHED - recording stopped. Chunks already written are kept.\n"
                + traceback.format_exc()
            )
            self.post("recording_fault", reason="RAW writer crashed")
            try:
                self.stop_cb("RAW writer crashed")
            except Exception:
                pass
            self._drain_after_crash()
        finally:
            try:
                self._close_chunk("writer crash" if crashed else "recording end")
            except Exception:
                log.critical("Closing last RAW chunk failed:\n" + traceback.format_exc())
            self._finish(crashed)

    def _drain_after_crash(self):
        """Hand every queued pool slot back so the acquisition thread can
        never block on a dead writer."""
        lost = 0
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            try:
                item = self.s.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is _END:
                break
            if isinstance(item, FramePacket):
                self.s.pool.release(item.slot)
                lost += 1
        if lost:
            with self.s.stats_lock:
                self.s.stats.lost_unwritable += lost
            log.critical(f"{lost} queued frame(s) could not be written after the writer crash.")

    def _finish(self, crashed):
        s = self.s
        st = s.snapshot()
        summary = {
            "application": APP_NAME,
            "recording": s.root.name,
            "start_system_utc": utc_iso_ns(s.start_system_ns),
            "end_system_utc": utc_iso_ns(time.time_ns()),
            "stop_reason": s.stop_reason,
            "writer_crashed": crashed,
            "frames_recorded": st.recorded,
            "raw_bytes_written": st.bytes_written,
            "chunks": st.chunks_closed,
            "frames_missing_during_recording": st.gaps_in_recording,
            "frames_lost_unwritable": st.lost_unwritable,
            "write_retries": st.write_retries,
            "ram_pool_frames": s.pool.n,
            "ram_pool_high_water": s.pool.high_water,
            "fps": s.fps,
            "frames_per_chunk": s.frames_per_chunk,
            "fsync_interval_s": FSYNC_INTERVAL_S,
            "timestamp_tick_frequency_hz": s.timestamp_frequency,
            "clock_anchors": [s.anchors[k] for k in sorted(s.anchors)],
        }
        if s.summary_extra is not None:
            try:
                summary.update(s.summary_extra(summary))
            except Exception:
                log.error("Could not add the Controller's fields to recording_summary.json:\n"
                          + traceback.format_exc())
        try:
            atomic_write_json(s.root / "recording_summary.json", stamp(summary))
        except Exception as exc:
            log.error(f"Could not write recording_summary.json: {exc}")
        for fh in (self.events_f, getattr(self, "events_jsonl_f", None)):
            if fh is None:
                continue
            try:
                fh.flush()
                os.fsync(fh.fileno())
                fh.close()
            except Exception:
                pass
        if s.active_lock is not None:
            try:
                s.active_lock.release()      # an open, locked file cannot be deleted on Windows
            except Exception:
                pass
        try:
            (s.staging / ACTIVE_MARKER).unlink(missing_ok=True)
        except Exception:
            pass
        if self.encoder is not None:
            # Joins once the last chunk is verified (or now, if it already is).
            self.encoder.submit_join(s.root)
        log.info(
            f"RECORDING FINISHED: {st.recorded:,} frames written in {st.chunks_closed} chunk(s) | "
            f"missing during recording: {st.gaps_in_recording} | unwritable: {st.lost_unwritable} | "
            f"{s.root}"
        )
        if s.log_handler is not None:
            log.removeHandler(s.log_handler)
            try:
                s.log_handler.close()
            except Exception:
                pass
        if s.owns_pool:
            s.pool.free_memory()
        s.finished.set()
        self.post("recording_finished", root=str(s.root))

    # ---------------- frames -------------------------------------------------

    def _handle_frame(self, p: FramePacket):
        s = self.s
        try:
            if self.chunk is None and not self._open_chunk(p):
                self._count_lost(p, "chunk could not be opened")
                return
            c = self.chunk
            mv = memoryview(p.array).cast("B")
            md5 = hashlib.md5(mv, usedforsecurity=False).hexdigest()
            offset = c.raw.size
            if not self._retry(lambda: c.raw.write_all(mv), "RAW frame write", c.raw.rollback):
                self._count_lost(p, "write failed")
                return
            frame_ns, latency_us = self._real_time(p, c.segment)
            c.rows.append([
                c.frames, p.received_index, p.block_id, p.frame_id,
                p.camera_timestamp_ticks, p.camera_timestamp_s,
                frame_ns if frame_ns is not None else "",
                utc_iso_ns(frame_ns) if frame_ns is not None else "",
                p.system_time_ns, utc_iso_ns(p.system_time_ns),
                "" if latency_us is None else round(latency_us, 1), p.monotonic_ns,
                p.exposure_us, p.gain_db, p.crc_ok,
                p.width, p.height, p.offset_x, p.offset_y, p.pixel_format,
                c.segment, offset, md5,
                p.illum_state,
                "" if p.pulse_index is None else p.pulse_index,
                "" if p.line_status is None else p.line_status,
            ])
            c.frames += 1
            c.end_received_index = p.received_index
            c.end_block_id = p.block_id
            c.end_frame_id = p.frame_id
            c.end_system_ns = p.system_time_ns
            with s.stats_lock:
                s.stats.recorded += 1
                s.stats.bytes_written += len(mv)
            self._fps_n += 1
        finally:
            s.pool.release(p.slot)

        if self.chunk is not None and self.chunk.frames >= s.frames_per_chunk:
            self._close_chunk("chunk complete")

    def _real_time(self, p: FramePacket, segment: int):
        """Camera tick -> real-world UTC ns, plus the host's lateness in us.

        The first frame of a segment pins the camera's tick counter to the host
        wall clock at that frame; every later frame of the segment is placed by
        the CAMERA's own clock relative to that pin. Windows can stall for
        50 ms without moving these numbers by a microsecond.

        Returns (None, None) when the camera gives no timestamp (chunk mode
        unavailable): then only the host columns exist and the recording's
        timing is host-accurate at best. That case is logged once."""
        s = self.s
        ts = p.camera_timestamp_ticks
        freq = s.timestamp_frequency
        if ts is None or not freq:
            if not self._no_cam_clock_logged:
                self._no_cam_clock_logged = True
                log.error("NO CAMERA TIMESTAMP: frame_time_ns/_utc stay empty and frame times can "
                          "only be taken from the host clock (jitters by milliseconds under load). "
                          "Check that chunk mode / ChunkTimestamp is enabled on this camera.")
            return None, None
        a = s.anchors.get(segment)
        if a is None:
            a = {
                "segment": segment,
                "anchor_ticks": ts,
                "anchor_tick_frequency_hz": freq,
                "anchor_system_time_ns": p.system_time_ns,
                "anchor_system_utc": utc_iso_ns(p.system_time_ns),
                "anchor_host_ns": p.monotonic_ns,
                "anchor_frame_id": p.frame_id,
                "anchor_received_index": p.received_index,
            }
            s.anchors[segment] = a
            log.info(f"Camera clock anchored for segment {segment}: camera tick {ts} "
                     f"= {a['anchor_system_utc']} (tick frequency {freq:,.0f} Hz). Every frame time "
                     "in this segment is placed by the camera's own clock from this point.")
            self._write_event(EventItem("clock_anchor", f"segment={segment} ticks={ts} "
                                                        f"utc={a['anchor_system_utc']}"))
        # Integer arithmetic on purpose. A UTC time in nanoseconds is ~1.7e18,
        # and float64 can only resolve ~400 ns that far from zero, so adding
        # the camera's offset as a float would throw away a hundred nanoseconds
        # of the very precision this whole mechanism exists to keep. Only the
        # offset itself (small) goes through a float.
        cam_rel_ns = (ts - a["anchor_ticks"]) * (1e9 / freq)
        frame_ns = int(a["anchor_system_time_ns"]) + int(round(cam_rel_ns))
        latency_us = ((p.monotonic_ns - a["anchor_host_ns"]) - cam_rel_ns) / 1000.0
        return frame_ns, latency_us

    def _count_lost(self, p: FramePacket, why: str):
        with self.s.stats_lock:
            self.s.stats.lost_unwritable += 1
        RL.log("lost_unwritable", logging.CRITICAL,
               f"FRAME LOST (could not be written to disk: {why}) received_index={p.received_index}", 2.0)
        self._write_event(EventItem("frame_lost_unwritable", why))

    def _retry(self, op, what, rollback=None) -> bool:
        """Run a disk operation until it succeeds. Frames wait in the RAM
        pool meanwhile. Only after STOP plus WRITER_GIVE_UP_AFTER_STOP_S of
        continuous failure are the remaining frames given up."""
        s = self.s
        attempt = 0
        first = None
        while True:
            if self.give_up and attempt:
                return False
            try:
                op()
                if attempt:
                    log.warning(f"{what}: recovered after {attempt} retr{'y' if attempt == 1 else 'ies'}.")
                    s.writer_state = "ok"
                    self.post("writer_ok")
                return True
            except OSError as exc:
                if rollback is not None:
                    rollback()
                attempt += 1
                now = time.monotonic()
                first = first or now
                s.writer_state = "DISK FULL" if is_disk_full_error(exc) else "write error"
                with s.stats_lock:
                    s.stats.write_retries += 1
                RL.log(
                    "writer_retry", logging.CRITICAL,
                    f"{what} FAILED ({s.writer_state}: {exc}). Retrying; frames are held in "
                    f"the RAM buffer ({s.pool.used()}/{s.pool.n} used).", 5.0,
                )
                if not s.accepting and now - first > WRITER_GIVE_UP_AFTER_STOP_S:
                    self.give_up = True
                    log.critical("Recording stopped and the disk is still failing: "
                                 "giving up on the remaining queued frames.")
                    return False
                time.sleep(min(0.05 * (2 ** min(attempt, 6)), 2.0))

    # ---------------- chunks -------------------------------------------------

    def _open_chunk(self, p: FramePacket) -> bool:
        s = self.s
        idx = self.next_index
        stem = f"chunk_{idx:05d}"
        raw_path = s.staging / f"{stem}.raw"
        csv_path = s.staging / f"{stem}_metadata.csv"
        info_path = s.staging / f"{stem}_info.json"
        info = {
            "application": APP_NAME,
            "recording": s.root.name,
            "chunk": {
                "index": idx,
                "stem": stem,
                "status": "recording",
                "width": s.width,
                "height": s.height,
                "pixel_format": s.pixel_format,
                "ffmpeg_pix_fmt": s.pixel_spec.ffmpeg_pix_fmt,
                "significant_bits": s.pixel_spec.significant_bits,
                "cfa_pattern": s.pixel_spec.cfa_pattern,
                "frame_bytes": s.frame_bytes,
                "fps": s.fps,
                "frames_per_chunk_target": s.frames_per_chunk,
                "segment": self.segment,
                "start_received_index": p.received_index,
                "start_block_id": p.block_id,
                "start_frame_id": p.frame_id,
                "start_system_time_ns": p.system_time_ns,
                "start_system_utc": utc_iso_ns(p.system_time_ns),
                "codec": s.codec,
                "encoder": s.encoder,
                "preset": s.preset,
                "crf": s.crf,
            },
            "camera": s.camera_info,
            "settings": s.settings,
        }
        holder = {}

        def op():
            raw = csvf = None
            try:
                s.staging.mkdir(parents=True, exist_ok=True)
                atomic_write_json(info_path, stamp(info))
                raw = AppendFile(raw_path, preallocate=s.frames_per_chunk * s.frame_bytes)
                csvf = AppendFile(csv_path)
                csvf.write_all(csv_line(CSV_HEADER))
            except Exception:
                for f in (raw, csvf):
                    if f is not None:
                        try:
                            f.close(sync=False)
                        except Exception:
                            pass
                for pth in (raw_path, csv_path):
                    try:
                        pth.unlink(missing_ok=True)
                    except Exception:
                        pass
                raise
            holder["raw"], holder["csv"] = raw, csvf

        if not self._retry(op, f"Opening {stem}"):
            return False
        raw = holder["raw"]
        if not raw.preallocated and IS_WINDOWS:
            RL.log("prealloc", logging.WARNING,
                   f"{stem}: could not reserve {mib(s.frames_per_chunk * s.frame_bytes):,.0f} MiB "
                   "for the chunk (disk nearly full?).", 60)
        self.chunk = _OpenChunk(
            index=idx, stem=stem, raw=raw, csv=holder["csv"],
            raw_path=raw_path, csv_path=csv_path, info_path=info_path,
            info=info, segment=self.segment,
        )
        self.next_index += 1
        return True

    def _flush_csv(self, c: _OpenChunk) -> bool:
        if not c.rows:
            return True
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerows(c.rows)
        data = buf.getvalue().encode("utf-8")
        try:
            c.csv.write_all(data)
        except OSError as exc:
            c.csv.rollback()
            RL.log("csv_fail", logging.ERROR,
                   f"{c.stem}: metadata CSV write failed ({exc}); rows kept in memory, will retry.", 10)
            return False
        c.rows_written += len(c.rows)
        c.rows.clear()
        return True

    def _close_chunk(self, reason: str):
        c = self.chunk
        if c is None:
            return
        self.chunk = None
        s = self.s

        for _ in range(10):
            if self._flush_csv(c):
                break
            time.sleep(0.5)
        for af in (c.raw, c.csv):
            try:
                af.close(sync=True)
            except OSError as exc:
                log.error(f"{c.stem}: fsync/close of {af.path.name} failed: {exc}")

        if c.frames == 0:
            for pth in (c.raw_path, c.csv_path, c.info_path):
                try:
                    pth.unlink(missing_ok=True)
                except Exception:
                    pass
            return

        ch = c.info["chunk"]
        ch.update({
            "status": "closed",
            "frame_count": c.frames,
            "raw_bytes": c.raw.size,
            "end_received_index": c.end_received_index,
            "end_block_id": c.end_block_id,
            "end_frame_id": c.end_frame_id,
            "end_system_utc": utc_iso_ns(c.end_system_ns) if c.end_system_ns else None,
            "close_reason": reason,
            "csv_rows_written": c.rows_written,
            "csv_complete": not c.rows,
            # How the frame_time_ns column of THIS chunk's CSV was produced.
            "clock_anchor": s.anchors.get(c.segment),
            "timestamp_tick_frequency_hz": s.timestamp_frequency,
        })
        try:
            atomic_write_json(c.info_path, stamp(c.info))
        except OSError as exc:
            # The open-time JSON + RAW size are still enough for the encoder.
            log.error(f"{c.stem}: could not update info JSON ({exc}).")

        with s.stats_lock:
            s.stats.chunks_closed += 1
        log.info(
            f"RAW chunk closed: {c.stem} | {c.frames:,} frames | "
            f"{mib(c.raw.size):,.1f} MiB | {reason}"
        )
        if self.encoder is not None:
            self.encoder.submit(ChunkJob(
                raw_path=c.raw_path, staging_dir=s.staging, final_dir=s.root,
                stem=c.stem, width=s.width, height=s.height, fps=s.fps,
                frame_count=c.frames, codec=s.codec, preset=s.preset, crf=s.crf,
                encoder=s.encoder, pixel_format=s.pixel_format,
            ))
        else:
            log.warning(f"{c.stem}: no encoder available; RAW kept for RECOVER.")

    # ---------------- events / housekeeping ----------------------------------

    # (see event_record() at module level for the JSON-lines format)

    def _open_events_file(self):
        path = self.s.root / "events.csv"
        new = not path.exists()
        self.events_f = open(path, "a", newline="", encoding="utf-8", buffering=1)
        self._events_csv = csv.writer(self.events_f)
        if new:
            self._events_csv.writerow(["system_time_utc", "system_time_ns", "event", "count", "detail"])
        # camrec: the same events as JSON lines with OpenTelemetry-log-model keys (plan §11)
        self.events_jsonl_f = open(self.s.root / "events.jsonl", "a", encoding="utf-8", newline="\n", buffering=1)

    def _write_event(self, ev: EventItem):
        if ev.kind == "frame_gap":
            with self.s.stats_lock:
                self.s.stats.gaps_in_recording += ev.count
        if self.events_f is None:
            return
        try:
            self._events_csv.writerow(
                [utc_iso_ns(ev.system_time_ns), ev.system_time_ns, ev.kind, ev.count, ev.detail]
            )
            jf = getattr(self, "events_jsonl_f", None)
            if jf is not None:
                jf.write(json.dumps(event_record(ev)) + "\n")
        except Exception as exc:
            RL.log("events_fail", logging.ERROR, f"events.csv write failed: {exc}", 30)

    def _periodic(self):
        s = self.s
        now = time.monotonic()
        c = self.chunk
        if c is not None and now - self._last_csv_flush >= CSV_FLUSH_INTERVAL_S:
            self._last_csv_flush = now
            self._flush_csv(c)

        if now - self._last_fsync >= FSYNC_INTERVAL_S:
            self._last_fsync = now
            t0 = time.perf_counter()
            if c is not None:
                try:
                    c.raw.fsync()
                    c.csv.fsync()
                except OSError as exc:
                    RL.log("fsync_fail", logging.ERROR, f"fsync failed: {exc}", 30)
            if self.events_f is not None:
                try:
                    self.events_f.flush()
                    os.fsync(self.events_f.fileno())
                except Exception:
                    pass
            dt = time.perf_counter() - t0
            if dt > 1.0:
                RL.log("fsync_slow", logging.INFO, f"fsync took {dt:.1f} s (slow disk; RAM buffer covers it).", 60)

        pc = time.perf_counter()
        if pc - self._fps_t0 >= 1.0:
            with s.stats_lock:
                s.stats.writer_fps = self._fps_n / (pc - self._fps_t0)
            self._fps_n = 0
            self._fps_t0 = pc

        if now - self._last_disk_check >= DISK_CHECK_INTERVAL_S:
            self._last_disk_check = now
            try:
                free = shutil.disk_usage(s.root).free
                with s.stats_lock:
                    s.stats.disk_free = free
                if free < DISK_RESERVE_BYTES + s.frames_per_chunk * s.frame_bytes:
                    RL.log("low_disk", logging.CRITICAL,
                           f"LOW DISK SPACE: {gb(free):.1f} GB free on the recording drive. "
                           "Free space now or recording will stall.", 30)
            except OSError:
                pass


EVENT_SEVERITY = {"frame_gap": "ERROR", "grab_failed": "ERROR", "crc_error": "ERROR", "write_failed": "ERROR",
                  "camera_lost": "ERROR", "disk_full": "ERROR", "usb_link_errors": "WARN", "usb_phy_errors": "WARN",
                  "pylon_missed": "ERROR", "pylon_failed": "ERROR",
                  "ram_buffer_full_wait": "WARN", "param_change": "WARN"}


def event_record(ev: EventItem) -> dict:
    """One events.jsonl line: OpenTelemetry log-model keys, no OTel dependency (plan §11)."""
    return {"time_unix_nano": int(ev.system_time_ns),
            "severity_text": EVENT_SEVERITY.get(ev.kind, "INFO"),
            "body": ev.detail or ev.kind,
            "attributes": {"event": ev.kind, "count": int(ev.count)}}
