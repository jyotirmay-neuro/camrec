"""The encode service: RAW chunk -> video, every frame verified, then the join (from v5.4's ChunkEncoder).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import csv
import hashlib
import logging
import logging.handlers
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from camrec.core.config import (
    ACTIVE_MARKER,
    APP_NAME,
    CODECS,
    CSV_HEADER,
    DECODED_MD5_SUFFIX,
    DEFAULT_FPS,
    DISK_RESERVE_BYTES,
    ENCODE_MAX_ATTEMPTS,
    ENCODE_RETRY_DELAY_S,
    MAX_MEAN_BIAS,
    MIN_FRAME_PSNR_DB,
    MIXED_WARNING_FILE,
    REAL_TIMESTAMPS_FILE,
    STAGING_DIRNAME,
    is_gpu_encoder,
)
from camrec.core.encoders import choose_preset, encoder_args, encoder_label, gpu_input_args
from camrec.core.frames import EncStats, est_ratio
from camrec.core.jobs import ChunkJob, JoinJob
from camrec.core.log import RL, log
from camrec.core.pixels import spec as pixel_spec
from camrec.core.recovery import chunk_stems, join_precheck, joined_path, load_csv_md5s, parse_framemd5
from camrec.core.schemas import stamp
from camrec.core.speed import saved_speed_table
from camrec.core.timing import (
    TIMEBASE_HZ,
    analyse_frame_timing,
    read_frame_table,
    real_timestamps_readme,
    timing_report_text,
    write_timestamps_v2,
)
from camrec.core.util import atomic_write_json, fsync_file, gb, mib, read_exact, read_json, tail_text
from camrec.core.verify import frame_quality
from camrec.platform.compat import (
    BELOW_NORMAL_PRIORITY_CLASS,
    CREATE_NO_WINDOW,
    IS_WINDOWS,
    win_bind_child_lifetime,
    win_resume,
    win_suspend,
)


class _EncoderShutdown(Exception):
    pass


def job_key(path) -> str:
    """Identity of a file for de-duplicating jobs. v5.4 lower-cased paths, which on Linux would merge two
    recordings whose folders differ only in case (e.g. Cam1 / cam1); normcase follows the OS's own rule."""
    return os.path.normcase(str(Path(path).resolve()))


class ChunkEncoder:
    """Encodes completed RAW chunks to MKV (H.265 / H.264 / FFV1), verifies
    every frame, and joins the chunks of a finished recording into one file.

    One long-lived thread, independent of the GUI: stopping a recording
    never waits for it. ffmpeg runs at below-normal priority and is
    suspended outright while the RAW writer is under pressure."""

    def __init__(self, tools: dict, pause_fn=None, post_event=None, ask_mixed=None, mixed_policy: str = "keep",
                 ask_mixed_nowait=None):
        """ask_mixed(job, exc) -> ('cpu' | 'gpu' | 'keep', who): asks the user
        (GUI) before a recording is mixed. Without it, mixed_policy decides:
        'console' (ask in the terminal), 'cpu', or 'keep' (keep the RAW).
        camrec: ask_mixed_nowait(job, exc) -> handle with poll() -> None | (answer, who) asks without
        blocking: the job is parked (requeued) until the answer arrives, other jobs keep going (plan §7.2)."""
        self.ask_mixed = ask_mixed
        self.ask_mixed_nowait = ask_mixed_nowait
        self.mixed_policy = mixed_policy
        self.declined: set[str] = set()
        self.ffmpeg = tools["ffmpeg"]
        self.version_line = tools.get("ffmpeg_version") or ""
        self._timing_table = None      # frame-timing columns, held only across one join
        vt = tools.get("version_tuple")
        self.version_tuple = vt
        self.fps_mode_args = (["-vsync", "passthrough"] if (vt and vt < (5, 1))
                              else ["-fps_mode", "passthrough"])
        # All cores: ffmpeg runs below normal priority, so the recorder's own
        # (high-priority) threads still win the CPU whenever they need it.
        self.threads = max(1, os.cpu_count() or 4)
        self.pause_fn = pause_fn or (lambda: False)
        self.post = post_event or (lambda *a, **k: None)
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.known: set[str] = set()
        self.stats = EncStats()
        self.proc = None
        self.suspended = False
        self.shutdown_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="VideoEncoder", daemon=True)
        self.thread.start()

    # ---------------- public -------------------------------------------------

    @staticmethod
    def _key(p) -> str:
        if isinstance(p, JoinJob):
            return "join:" + job_key(p.root)
        if isinstance(p, ChunkJob):
            p = p.raw_path
        return job_key(p)

    def submit(self, job: ChunkJob) -> bool:
        key = self._key(job)
        with self.lock:
            if key in self.known:
                return False
            self.known.add(key)
        self.q.put(job)
        return True

    def submit_join(self, root: Path) -> bool:
        """Queue a join of this recording, if it looks complete. The join
        itself re-checks everything when it runs."""
        try:
            ok, _why = join_precheck(Path(root))
        except Exception:
            ok = False
        return self.submit(JoinJob(Path(root))) if ok else False

    def pending(self) -> int:
        with self.lock:
            return len(self.known)

    def snapshot(self) -> EncStats:
        with self.lock:
            return EncStats(**asdict(self.stats))

    def shutdown(self, kill=True, timeout=5.0):
        self.shutdown_event.set()
        with self.lock:
            p = self.proc
        if p is not None and kill:
            self._kill(p)
        self.thread.join(timeout=timeout)

    # ---------------- worker -------------------------------------------------

    def _set_state(self, state, current=None):
        with self.lock:
            self.stats.state = state
            if current is not None:
                self.stats.current = current

    def _run(self):
        while not self.shutdown_event.is_set():
            try:
                job = self.q.get(timeout=0.5)
            except queue.Empty:
                if not self.pending():
                    self._set_state("idle", "")
                continue
            if job.not_before > time.monotonic():
                self.q.put(job)
                time.sleep(0.2)
                continue

            if getattr(job, "pending_decision", None) is not None:
                ans = job.pending_decision.poll()
                if ans is None:                        # parked: still waiting for the answer
                    job.not_before = time.monotonic() + 0.5
                    self.q.put(job)
                    continue
                job.pending_decision = None
                try:
                    requeue = self._apply_decision(job, *ans, self._session_fallback(job.final_dir),
                                                   job.pending_reason)
                except _EncoderShutdown:
                    break
                if not requeue:
                    log.critical(f"{job.stem}: giving up; RAW chunk RETAINED: {job.raw_path}")
                    self.post("video_error", stem=job.stem)
                    with self.lock:
                        self.known.discard(self._key(job))
                    continue

            key = self._key(job)
            if isinstance(job, JoinJob):
                try:
                    self._join(job.root)
                except _EncoderShutdown:
                    log.warning(f"Encoder stopped while joining {job.root.name}; the chunks are kept "
                                "and joined at the next start.")
                    break
                except Exception as exc:
                    with self.lock:
                        self.stats.join_errors += 1
                    log.error(f"JOIN FAILED {job.root.name}: {exc}. The verified chunks are kept.")
                finally:
                    with self.lock:
                        self.known.discard(key)
                    self._set_state(self.stats.state, "")
                continue
            done = True
            try:
                self._wait_for_resources(job)
                self._process(job)
            except _EncoderShutdown:
                log.warning(f"Encoder stopped during {job.stem}; RAW kept for RECOVER.")
                break
            except Exception as exc:
                with self.lock:
                    self.stats.video_errors += 1
                log.error(f"VIDEO ERROR {job.stem} ({'GPU ' + job.encoder if is_gpu_encoder(job.encoder) else 'attempt ' + str(job.attempt) + '/' + str(ENCODE_MAX_ATTEMPTS)}): {exc}")
                self._write_error_manifest(job, exc)
                try:
                    requeued = self._after_failure(job, exc)
                except _EncoderShutdown:
                    log.warning(f"Encoder stopped during {job.stem}; RAW kept for RECOVER.")
                    break
                if requeued:
                    done = False
                    self.q.put(job)
                else:
                    log.critical(f"{job.stem}: giving up; RAW chunk RETAINED: {job.raw_path}")
                    self.post("video_error", stem=job.stem)
            finally:
                if done:
                    with self.lock:
                        self.known.discard(key)
                self._set_state(self.stats.state, "")
        self._set_state("stopped", "")

    def _check_shutdown(self, proc=None):
        if self.shutdown_event.is_set():
            if proc is not None:
                self._kill(proc)
            raise _EncoderShutdown()

    # ---------------- GPU failure -> mixed recording (asked first) -----------

    def _after_failure(self, job: ChunkJob, exc) -> bool:
        """Decide what happens to a chunk whose encode/verify failed. True =
        requeued. A GPU chunk is first retried on the GPU (driver resets are
        often short); then the user is ASKED before the recording is mixed
        (GPU chunks + CPU chunks)."""
        if not job.raw_path.exists():
            return False
        job.recovery = True            # retry with byte-for-byte RAW comparison
        job.not_before = time.monotonic() + ENCODE_RETRY_DELAY_S
        if not is_gpu_encoder(job.encoder):
            if job.attempt < ENCODE_MAX_ATTEMPTS:
                job.attempt += 1
                log.warning(f"{job.stem}: retrying in {ENCODE_RETRY_DELAY_S:.0f} s with full RAW comparison.")
                return True
            return False
        job.gpu_failures += 1
        if job.gpu_failures == 1:
            log.warning(f"{job.stem}: GPU encoder {job.encoder} failed; trying the GPU once more in "
                        f"{ENCODE_RETRY_DELAY_S:.0f} s.")
            return True
        fb = self._session_fallback(job.final_dir)
        if fb:
            decision, who = "cpu", fb.get("approved_by", "earlier decision")
        else:
            with self.lock:
                declined = self._key(job.final_dir) in self.declined
            if self.ask_mixed_nowait is not None and not declined:
                job.pending_decision = self.ask_mixed_nowait(job, exc)
                job.pending_reason = str(exc)
                log.warning(f"{job.stem}: waiting for an answer about the GPU failure; this chunk is parked, "
                            "other recordings keep encoding.")
                return True
            decision, who = self._decide_mixed(job, exc)
        return self._apply_decision(job, decision, who, fb, str(exc))

    def _apply_decision(self, job: ChunkJob, decision: str, who: str, fb: dict | None, reason: str) -> bool:
        """Act on the mixed-encoder answer for one failed GPU chunk. True = requeued."""
        if decision == "gpu":
            job.gpu_failures = 1        # one more failure asks again
            log.warning(f"{job.stem}: trying the GPU again ({who}).")
            return True
        if decision == "cpu":
            if not fb:
                fb = self._record_fallback(job, who, reason)
            self._apply_fallback(job, fb)
            job.attempt = 1
            return True
        with self.lock:
            self.declined.add(self._key(job.final_dir))
        log.critical(f"{job.stem}: GPU failed and switching to the CPU was declined ({who}). The RAW is "
                     "KEPT; finish it later with 'Finish unfinished videos...' (on a PC where this GPU works, "
                     "or choose the CPU then).")
        return False

    def _decide_mixed(self, job: ChunkJob, exc) -> tuple[str, str]:
        """('cpu' | 'gpu' | 'keep', who decided)."""
        with self.lock:
            if self._key(job.final_dir) in self.declined:
                return "keep", "declined earlier for this recording"
        if self.ask_mixed is not None:
            self._set_state(f"WAITING FOR YOUR ANSWER: GPU failed ({job.stem})", job.stem)
            ans = self.ask_mixed(job, exc)
            self._check_shutdown()
            return ans
        if self.mixed_policy == "console" and sys.stdin is not None and sys.stdin.isatty():
            print(f"\nGPU encoder {job.encoder} failed for {job.final_dir.name}/{job.stem}: {exc}\n"
                  "  c = encode the rest of this recording on the CPU (merged video tagged MIXED-ENCODERS)\n"
                  "  g = try the GPU again\n"
                  "  k = keep the RAW, decide later", flush=True)
            while True:
                a = input("c / g / k ? ").strip().lower()[:1]
                if a in ("c", "g", "k"):
                    return {"c": "cpu", "g": "gpu", "k": "keep"}[a], "user (console)"
        if self.mixed_policy == "cpu":
            return "cpu", "--mixed cpu"
        return "keep", "no one to ask (use --mixed cpu to allow)"

    def _session_fallback(self, root: Path) -> dict | None:
        sess = read_json(Path(root) / "session.json") or {}
        fb = sess.get("encoder_fallback")
        return fb if isinstance(fb, dict) and fb.get("encoder") else None

    def _record_fallback(self, job: ChunkJob, who: str, reason: str) -> dict:
        """Remember in session.json that this recording continues on the CPU
        (so the rest of it, and a later recovery, do the same), and why."""
        cpu = CODECS[job.codec]["lib"]
        lines = [x.strip() for x in str(reason).splitlines() if x.strip()]
        best = ([x for x in lines if re.search(r"could not open|not supported|no device|cannot load|"
                                                 r"no capable|out of memory", x, re.I)]
                or [x for x in lines if re.search(r"error|failed", x, re.I) and "Terminating thread" not in x]
                or lines[-1:] or [""])
        reason = re.sub(r"\[[^\]]*@ [0-9a-fx]+\]\s*", "", best[0])
        fb = {
            "from_chunk": job.stem,
            "gpu_encoder": job.encoder,
            "encoder": cpu,
            "preset": choose_preset(job.codec, job.width, job.height, job.fps, saved_speed_table())[0],
            "crf": float(CODECS[job.codec]["crf"]),
            "approved_by": who,
            "reason": reason[:500],
            "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        p = job.final_dir / "session.json"
        sess = read_json(p) or {}
        sess["encoder_fallback"] = fb
        try:
            atomic_write_json(p, sess)
        except OSError as exc2:
            log.error(f"Could not write the CPU fallback into {p}: {exc2}")
        log.warning(f"{job.final_dir.name}: GPU encoder {job.encoder} failed at {job.stem}; the rest of this "
                    f"recording is encoded on the CPU ({cpu}, approved by: {who}). The merged video will be "
                    "tagged MIXED-ENCODERS. Nothing is lost.")
        self.post("mixed_encoders", root=str(job.final_dir), stem=job.stem, who=who)
        return fb

    @staticmethod
    def _apply_fallback(job: ChunkJob, fb: dict):
        job.encoder, job.preset, job.crf = fb["encoder"], fb["preset"], float(fb["crf"])

    def _wait_for_resources(self, job: ChunkJob):
        while True:
            self._check_shutdown()
            if self.pause_fn():
                self._set_state("waiting: RAW writer has priority", job.stem)
                time.sleep(0.5)
                continue
            raw_size = job.raw_path.stat().st_size
            free = shutil.disk_usage(job.final_dir if job.final_dir.exists() else job.staging_dir).free
            with self.lock:
                ratio = est_ratio(job.codec, self.stats)
            need = raw_size * ratio * 1.5 + DISK_RESERVE_BYTES / 2
            if free < need:
                self._set_state("waiting: disk space", job.stem)
                RL.log("enc_space", logging.CRITICAL,
                       f"Encoder waiting: {gb(free):.1f} GB free, ~{gb(need):.1f} GB needed to "
                       f"encode {job.stem}. FREE DISK SPACE.", 30)
                time.sleep(2.0)
                continue
            return

    def _spawn(self, cmd, stdout, stderr):
        flags = (CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS) if IS_WINDOWS else 0
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=stdout,
                                stderr=stderr, creationflags=flags)
        win_bind_child_lifetime(proc)
        with self.lock:
            self.proc = proc
            self.suspended = False
        return proc

    def _release_proc(self, proc):
        with self.lock:
            if self.suspended:
                win_resume(proc)
                self.suspended = False
            if self.proc is proc:
                self.proc = None

    def _kill(self, proc):
        try:
            if self.suspended:
                win_resume(proc)
            proc.kill()
        except Exception:
            pass

    def _pause_control(self, proc) -> bool:
        want = self.pause_fn()
        if want and not self.suspended:
            if win_suspend(proc):
                self.suspended = True
                self._set_state("paused: RAW writer has priority")
                RL.log("enc_pause", logging.INFO, "Encoder paused: RAW writer needs the disk.", 30)
        elif not want and self.suspended:
            win_resume(proc)
            self.suspended = False
        return self.suspended

    def _process(self, job: ChunkJob):
        fb = job.frame_bytes
        prof = CODECS[job.codec]
        layout = pixel_spec(job.pixel_format)
        if not prof["lossless"] and layout.significant_bits > 8:
            log.warning(f"{job.stem}: {job.codec} encodes {layout.significant_bits}-bit {job.pixel_format} "
                        "through 8-bit yuv420p; precision reduction is recorded in chunk verification")
        raw_size = job.raw_path.stat().st_size
        n, tail = divmod(raw_size, fb)
        mode = "raw" if job.recovery else "csv"
        if not prof["lossless"]:
            mode = "quality"        # always against the RAW: pixels + RAW MD5
        if job.frame_count is not None and (job.frame_count != n or tail):
            log.warning(f"{job.stem}: RAW size {raw_size} != {job.frame_count} x {fb}; "
                        f"using {n} complete frames with RAW comparison.")
            mode = "raw" if prof["lossless"] else "quality"
        if tail:
            log.warning(f"{job.stem}: ignoring {tail} trailing bytes (incomplete last frame "
                        "from an interrupted write).")
        if n == 0:
            raise RuntimeError("RAW chunk contains no complete frame")

        staging_csv = job.staging_dir / f"{job.stem}_metadata.csv"
        final_csv = job.final_dir / f"{job.stem}_metadata.csv"
        staging_info = job.staging_dir / f"{job.stem}_info.json"
        final_info = job.final_dir / f"{job.stem}_info.json"
        md5s = load_csv_md5s([staging_csv, final_csv])
        info = read_json(staging_info) or read_json(final_info) or {}

        job.final_dir.mkdir(parents=True, exist_ok=True)
        out = job.final_dir / f"{job.stem}.mkv"
        tmp = job.final_dir / f"{job.stem}.mkv.partial"
        ff_log = job.staging_dir / f"{job.stem}_ffmpeg.log"
        tmp.unlink(missing_ok=True)

        job.encoder = job.encoder or prof["lib"]
        if is_gpu_encoder(job.encoder):
            fallback = self._session_fallback(job.final_dir)
            if fallback:      # the user already moved this recording to the CPU
                self._apply_fallback(job, fallback)
        enc_args = encoder_args(job.codec, job.preset, job.crf, job.width, job.height, job.encoder)
        try:
            self._set_state(f"encoding {job.stem} ({prof['name']}"
                            f"{', GPU' if is_gpu_encoder(job.encoder) else ''})", job.stem)
            t0 = time.monotonic()
            cmd = [
                self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                *gpu_input_args(job.encoder),
                "-f", "rawvideo", "-pix_fmt", pixel_spec(job.pixel_format).ffmpeg_pix_fmt,
                "-video_size", f"{job.width}x{job.height}",
                "-framerate", f"{job.fps:.6f}",
                "-i", str(job.raw_path),
                "-frames:v", str(n),
                "-map", "0:v:0", "-an", "-sn", "-dn",
                *self.fps_mode_args,
                *enc_args,
                "-threads", str(self.threads),
                # A chunk keeps the nominal 1/fps grid: it is encoded while the
                # recording is still running, so the rate the camera really ran
                # at is not known yet, and the stream-copy join below can only
                # be proven packet for packet if nothing here is clever. Its
                # frame times are Matroska's 1 ms ticks (ffmpeg's matroska
                # muxer takes no timescale option); the join puts the real
                # times in, in microseconds.
                "-f", "matroska", str(tmp),
            ]
            self._run_to_end(cmd, ff_log)
            enc_s = time.monotonic() - t0
            if not tmp.exists() or tmp.stat().st_size == 0:
                raise RuntimeError("ffmpeg produced no output")

            self._set_state(f"verifying {job.stem}", job.stem)
            t1 = time.monotonic()
            raw_vs_csv, n_md5, n_raw, quality, decoded = self._verify(job, tmp, n, md5s, mode, ff_log)
            ver_s = time.monotonic() - t1

            # The MKV must be on the platter before the RAW may go.
            fsync_file(tmp)
            os.replace(tmp, out)
            dpath = job.final_dir / f"{job.stem}{DECODED_MD5_SUFFIX}"
            dtmp = dpath.with_name(dpath.name + ".partial")
            dtmp.write_text("".join(f"{m}\n" for m in decoded), encoding="ascii")
            os.replace(dtmp, dpath)
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            raise

        mkv_bytes = out.stat().st_size
        ratio = mkv_bytes / float(n * fb)
        retain_raw = bool(raw_vs_csv)
        ch = info.setdefault("chunk", {})
        ch.update({
            "status": "verified" if not retain_raw else "verified_raw_differs_from_acquisition",
            "verified_frames": n,
            "mkv": out.name,
            "mkv_bytes": mkv_bytes,
            "raw_bytes_encoded": n * fb,
            "raw_trailing_bytes_ignored": tail,
            "compression_ratio": ratio,
            "codec": job.codec,
            "encoder": job.encoder,
            "preset": job.preset,
            "crf": job.crf,
        })
        if not prof["lossless"] and layout.significant_bits > 8:
            ch["precision_reduction"] = {"source_bits": layout.significant_bits, "encoded_bits": 8,
                                         "method": "full-range yuv420p conversion"}
        if prof["lossless"]:
            method = ("decode FFV1 (fps_mode passthrough) and compare every frame: MD5 recorded "
                      "at acquisition, or byte-for-byte against the RAW chunk; exact frame count")
        else:
            method = (f"decode {prof['name']} (fps_mode passthrough), exact frame count; every RAW "
                      "frame's MD5 compared with the MD5 recorded at acquisition; every decoded frame "
                      f"compared with its RAW frame: PSNR >= {MIN_FRAME_PSNR_DB:g} dB and "
                      f"|mean bias| <= {quality['max_mean_bias_allowed']:g} stored LSBs "
                      "(visually lossless, not bit-exact)")
        info["verification"] = {
            "method": method,
            "mode": mode,
            "frames": n,
            "frames_checked_against_acquisition_md5": n_md5,
            "frames_checked_against_raw_bytes": n_raw,
            "raw_frames_differing_from_acquisition_md5": raw_vs_csv[:1000],
            "raw_retained": retain_raw,
            "codec": job.codec,
            "encoder": job.encoder,
            "lossless": prof["lossless"],
            **({"quality": quality} if quality else {}),
            "ffmpeg": self.version_line,
            "encoder_args": enc_args,
            "encode_seconds": round(enc_s, 2),
            "verify_seconds": round(ver_s, 2),
            "verified_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "attempt": job.attempt,
        }
        atomic_write_json(final_info, stamp(info))
        if staging_csv.exists() and staging_csv != final_csv:
            os.replace(staging_csv, final_csv)

        if retain_raw:
            with self.lock:
                self.stats.raw_retained_corrupt += 1
            log.critical(
                f"{job.stem}: the MKV matches the RAW file, but {len(raw_vs_csv)} RAW "
                f"frame(s) differ from the MD5 taken at acquisition (disk corruption / power "
                f"loss?). RAW RETAINED for inspection: {job.raw_path}"
            )
        else:
            job.raw_path.unlink()
            if staging_info != final_info:
                staging_info.unlink(missing_ok=True)
            try:
                if ff_log.exists() and ff_log.parent != job.final_dir:
                    if not re.search(rb"\n[^#]", b"\n" + ff_log.read_bytes()):
                        ff_log.unlink()   # only our own '#' command lines: nothing to keep
                    else:
                        os.replace(ff_log, job.final_dir / ff_log.name)
            except OSError:
                pass

        with self.lock:
            self.stats.verified_chunks += 1
            self.stats.raw_deleted += 0 if retain_raw else 1
            self.stats.encoded_bytes += mkv_bytes
            old = self.stats.ratios.get(job.codec)
            self.stats.ratios[job.codec] = ratio if old is None else 0.7 * old + 0.3 * ratio
            self.stats.last_encode_fps = n / max(enc_s, 1e-6)
        q = (f" | PSNR min {quality['psnr_min_db']:.1f} dB, mean {quality['psnr_mean_db']:.1f} dB"
             if quality else " | bit-exact")
        log.info(
            f"VERIFIED {job.stem}: {n:,} frames -> {mib(mkv_bytes):,.1f} MiB {prof['name']}"
            f"{' (GPU ' + job.encoder + ')' if is_gpu_encoder(job.encoder) else ''} "
            f"({ratio:.2%} of RAW){q} | encode {enc_s:.0f} s, verify {ver_s:.0f} s | "
            f"{'RAW RETAINED' if retain_raw else 'RAW deleted'}"
        )
        if job.staging_dir.name == STAGING_DIRNAME and not (job.staging_dir / ACTIVE_MARKER).exists():
            try:
                job.staging_dir.rmdir()   # only succeeds when empty
            except OSError:
                pass
        if not retain_raw:
            self.submit_join(job.final_dir)     # no-op until the whole recording is verified

    def _run_to_end(self, cmd, ff_log: Path):
        with open(ff_log, "ab") as lf:
            lf.write(f"# {datetime.now().isoformat(timespec='seconds')} {' '.join(cmd)}\n".encode())
            lf.flush()
            proc = self._spawn(cmd, stdout=subprocess.DEVNULL, stderr=lf)
            try:
                while proc.poll() is None:
                    self._pause_control(proc)
                    self._check_shutdown(proc)
                    time.sleep(0.2)
            finally:
                self._release_proc(proc)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg exit code {proc.returncode}: {tail_text(ff_log)}")

    def _verify(self, job: ChunkJob, video: Path, n: int, md5s: dict, mode: str, ff_log: Path):
        fb = job.frame_bytes
        layout = pixel_spec(job.pixel_format)
        bias_limit = MAX_MEAN_BIAS * (1 << max(0, layout.significant_bits - 8))
        cmd = [
            self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
            "-threads", str(self.threads),
            "-i", str(video), "-map", "0:v:0", *self.fps_mode_args,
            "-f", "rawvideo", "-pix_fmt", pixel_spec(job.pixel_format).ffmpeg_pix_fmt, "pipe:1",
        ]
        buf = bytearray(fb)
        mv = memoryview(buf)
        rbuf = bytearray(fb)
        rmv = memoryview(rbuf)
        raw_vs_csv = []
        n_md5 = n_raw = 0
        failure = None
        raw_f = None
        quality = None
        decoded = []        # MD5 of every DECODED frame (proves later joins frame by frame)
        q_min, q_sum, q_worst, q_maxabs, q_bias = 999.0, 0.0, -1, 0, 0.0
        with open(ff_log, "ab") as lf:
            lf.write(f"# {datetime.now().isoformat(timespec='seconds')} {' '.join(cmd)}\n".encode())
            lf.flush()
            proc = self._spawn(cmd, stdout=subprocess.PIPE, stderr=lf)
            try:
                for i in range(n):
                    if i % 16 == 0:
                        while self._pause_control(proc):
                            self._check_shutdown(proc)
                            time.sleep(0.2)
                        self._check_shutdown(proc)
                    if read_exact(proc.stdout, mv) != fb:
                        failure = f"decoded video ended early at frame {i} of {n}"
                        break
                    dmd5 = hashlib.md5(buf, usedforsecurity=False).hexdigest()
                    decoded.append(dmd5)
                    if mode == "quality":
                        # Visually lossless: the RAW must be what the camera sent (MD5)
                        # and the decoded frame must be close to it.
                        if raw_f is None:
                            raw_f = open(job.raw_path, "rb")
                        raw_f.seek(i * fb)
                        if read_exact(raw_f, rmv) != fb:
                            failure = f"RAW ended early at frame {i}"
                            break
                        n_raw += 1
                        acq = md5s.get(i)
                        if acq is not None:
                            if hashlib.md5(rbuf, usedforsecurity=False).hexdigest() != acq:
                                raw_vs_csv.append(i)
                            else:
                                n_md5 += 1
                        psnr, bias, maxabs = frame_quality(mv, rmv, pixel_format=job.pixel_format)
                        q_sum += psnr
                        if psnr < q_min:
                            q_min, q_worst = psnr, i
                        q_maxabs = max(q_maxabs, maxabs)
                        if abs(bias) > abs(q_bias):
                            q_bias = bias
                        if psnr < MIN_FRAME_PSNR_DB:
                            failure = (f"frame {i}: PSNR {psnr:.1f} dB is below the minimum "
                                       f"{MIN_FRAME_PSNR_DB:g} dB")
                            break
                        if abs(bias) > bias_limit:
                            failure = (f"frame {i}: decoded brightness differs from the RAW by "
                                       f"{bias:+.2f} stored LSBs on average (max {bias_limit:g})")
                            break
                        continue
                    expected = md5s.get(i) if mode == "csv" else None
                    if expected is not None:
                        if dmd5 != expected:
                            failure = f"frame {i}: decoded MD5 differs from the MD5 taken at acquisition"
                            break
                        n_md5 += 1
                    else:
                        if raw_f is None:
                            raw_f = open(job.raw_path, "rb")
                        raw_f.seek(i * fb)
                        if read_exact(raw_f, rmv) != fb:
                            failure = f"RAW ended early at frame {i}"
                            break
                        if buf != rbuf:
                            failure = f"frame {i}: decoded pixels differ from the RAW chunk"
                            break
                        n_raw += 1
                        acq = md5s.get(i)
                        if acq is not None and hashlib.md5(rbuf, usedforsecurity=False).hexdigest() != acq:
                            raw_vs_csv.append(i)
                if failure is None and proc.stdout.read(1):
                    failure = f"decoded video has MORE than {n} frames"
            finally:
                if raw_f is not None:
                    raw_f.close()
                if failure is not None or self.shutdown_event.is_set():
                    self._kill(proc)
                try:
                    proc.stdout.close()
                except Exception:
                    pass
                rc = proc.wait()
                self._release_proc(proc)
        if failure:
            raise RuntimeError("VERIFICATION FAILED: " + failure)
        if rc != 0:
            raise RuntimeError(f"ffmpeg decode exit code {rc}: {tail_text(ff_log)}")
        if mode == "quality":
            quality = {
                "psnr_min_db": round(q_min, 2),
                "psnr_mean_db": round(q_sum / max(n, 1), 2),
                "worst_frame": q_worst,
                "max_abs_error": q_maxabs,
                "max_mean_bias": round(q_bias, 3),
                "min_psnr_required_db": MIN_FRAME_PSNR_DB,
                "max_mean_bias_allowed": bias_limit,
                "psnr_peak": layout.psnr_peak,
            }
        return raw_vs_csv, n_md5, n_raw, quality, decoded

    # ---------------- join ---------------------------------------------------

    def _packet_hashes(self, video: Path, work: Path, ff_log: Path):
        out = work / ".framemd5.tmp"
        out.unlink(missing_ok=True)
        try:
            self._run_to_end([self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                              "-i", str(video), "-map", "0:v:0", "-c", "copy",
                              "-f", "framemd5", str(out)], ff_log)
            return parse_framemd5(out)
        finally:
            out.unlink(missing_ok=True)

    def _join(self, root: Path):
        """All chunks verified + recording finished -> one file, by stream
        copy (no re-encode). Proven identical packet by packet before the
        chunk files are deleted."""
        root = Path(root)
        ok, why = join_precheck(root)
        if not ok:
            log.info(f"Join {root.name}: not now ({why}).")
            return
        summary = read_json(root / "recording_summary.json")
        if summary is None:
            summary = {"recording": root.name,
                       "note": "program ended without a summary (crash / power cut); written by the join"}
        if (summary.get("joined") or {}).get("file"):
            self._join_cleanup(root, summary["joined"])
            return

        chunks, problems = [], []
        for stem in chunk_stems(root):
            ch = (read_json(root / f"{stem}_info.json") or {}).get("chunk") or {}
            mkv = root / f"{stem}.mkv"
            if ch.get("status") != "verified":
                problems.append(f"{stem}: {ch.get('status') or 'no info'}")
            elif not mkv.exists():
                problems.append(f"{stem}.mkv missing")
            else:
                chunks.append((stem, ch, mkv))
        if problems:
            log.warning(f"Join {root.name}: NOT joined, the chunks are kept as they are "
                        f"({'; '.join(problems[:5])}).")
            return
        expected = summary.get("chunks")
        if isinstance(expected, int) and expected != len(chunks):
            log.warning(f"Join {root.name}: NOT joined: the recording closed {expected} chunk(s) but "
                        f"{len(chunks)} verified chunk video(s) exist. The chunks are kept.")
            return
        geo = {(c.get("width"), c.get("height"), c.get("codec"), c.get("pixel_format", "Mono8"))
               for _, c, _ in chunks}
        if len(geo) != 1:
            log.warning(f"Join {root.name}: NOT joined: chunks differ in frame size or codec. The chunks are kept.")
            return
        # plan §7.2: the "same encoder" key includes the ffmpeg version
        # FFmpeg build identity lives in the verification section of each
        # chunk info file, alongside the exact encoder arguments. A version
        # change can alter the bitstream even if codec/preset/CRF agree.
        encs = set()
        for stem, c, _ in chunks:
            info = read_json(root / f"{stem}_info.json") or {}
            version = (info.get("verification") or {}).get("ffmpeg") or c.get("ffmpeg")
            encs.add((c.get("encoder"), c.get("preset"), c.get("crf"), version))
        fallback = self._session_fallback(root)
        # camrec: an approved GPU->CPU fallback makes the recording mixed even when every chunk ended up on the
        # CPU (a fallback on the first chunk): it was not encoded with the encoder it was bound to.
        mixed = len(encs) > 1 or bool(fallback)
        if mixed and not fallback:
            log.warning(f"Join {root.name}: NOT joined: the chunks were made with different encoders and "
                        "nobody approved a mixed recording. The chunks are kept.")
            return
        codec = chunks[0][1].get("codec") or "FFV1"
        pixel_format = chunks[0][1].get("pixel_format") or "Mono8"
        if mixed and CODECS[codec]["lossless"]:
            log.warning(f"Join {root.name}: NOT joined: FFV1 chunks with different settings. The chunks are kept.")
            return
        total = sum(int(c["verified_frames"]) for _, c, _ in chunks)
        total_bytes = sum(m.stat().st_size for _, _, m in chunks)
        need = total_bytes * (2.1 if mixed else 1.05) + DISK_RESERVE_BYTES
        free = shutil.disk_usage(root).free
        if free < need:
            log.warning(f"Join {root.name}: NOT joined now: {gb(free):.1f} GB free, joining needs "
                        f"~{gb(need):.1f} GB. The chunks are kept; it is tried again at the next start.")
            return

        fps = float(chunks[0][1].get("fps") or DEFAULT_FPS)
        # WHEN the real timestamps go into the video: here, at the join, and
        # nowhere earlier. A chunk is encoded while the recording is still
        # running, so its true rate is not known yet, and its presentation
        # times must stay on the nominal grid for the stream-copy join to be
        # provable packet for packet. At the join the whole session's camera
        # timestamps exist, so the frame times can be put on the rate the
        # camera actually ran at.
        #
        # HOW: ffmpeg's CLI cannot read a per-frame timestamp list for a
        # stream copy - the setts bitstream filter only computes timestamps
        # from an expression. So the video gets the exact MEASURED rate
        # (constant, so the expression can express it: every frame's time
        # rescaled from the nominal grid to the measured one, which removes
        # the camera-vs-nominal clock drift), and the exact per-frame times go
        # beside it in the metadata CSV and in a Matroska v2 timestamp file
        # that mkvmerge can apply losslessly. _check_pts then proves the
        # joined file really sits on that grid.
        timing = self._session_timing(root, chunks, fps)
        real_fps = timing.get("measured_fps") or None
        # Ticks per frame on the measured grid, in the 1 us base the setts
        # filter is told to output in. The divisor that turns an input packet's
        # PTS back into its frame index is NOT known here: it depends on the
        # chunk container's timebase (Matroska quantises to 1 ms whatever
        # -video_track_timescale asks), so it is read from the chunks below.
        # A gated or irregular trigger train has no single frame rate. Keep the encoded packets on
        # their nominal grid; the sidecar timestamps carry the actual per-frame camera times.
        real_tick = (TIMEBASE_HZ / real_fps) if real_fps and timing.get("cfr_ok") else None
        segments = self._segments(chunks)
        out = joined_path(root, codec, mixed)
        tmp = out.with_name(out.name + ".partial")
        csv_out = root / f"{root.name}_metadata.csv"
        csv_tmp = csv_out.with_name(csv_out.name + ".partial")
        lst = root / ".join_list.ffconcat"
        work = root / ".join_work"
        ff_log = root / "join_ffmpeg.log"
        comment = (f"{APP_NAME}; {total} frames at "
                   + (f"{real_fps:.6f} fps measured from the camera clock (nominal {fps:g})"
                      if real_fps else f"{fps:g} fps (nominal; no camera clock available)")
                   + "; every frame verified against the camera RAW. "
                   + ("MIXED ENCODERS: " + "; ".join(
                       f"frames {s['first_frame']}-{s['last_frame']}: {s['label']}" for s in segments)
                      if mixed else segments[0]["label"]))
        self._set_state(f"joining {root.name} ({len(chunks)} chunks{', MIXED' if mixed else ''})", root.name)
        log.info(f"Joining {root.name}: {len(chunks)} chunks, {total:,} frames, "
                 f"{mib(total_bytes):,.0f} MiB -> {out.name}" + (" (MIXED ENCODERS)" if mixed else ""))
        t0 = time.monotonic()
        try:
            tmp.unlink(missing_ok=True)
            fmt = "mp4" if out.suffix == ".mp4" else "matroska"
            # A fallback on the first chunk is labelled MIXED for audit, but all
            # chunks then have identical headers. Use the packet-exact copy path;
            # Annex-B conversion is only needed when headers actually differ.
            if len(encs) == 1:
                # 1. what every chunk holds, packet by packet
                want, extradata = [], set()
                for stem, ch, mkv in chunks:
                    self._check_shutdown()
                    hs, ed, _, tb_in = self._packet_hashes(mkv, root, ff_log)
                    if len(hs) != int(ch["verified_frames"]):
                        raise RuntimeError(f"{stem}: {len(hs)} packets but {ch['verified_frames']} frames verified")
                    want += hs
                    extradata.add(ed)
                if len(extradata) != 1:
                    raise RuntimeError("the chunks' codec headers differ; they cannot be joined by stream copy")
                # 2. stream copy into one file. auto_convert 0: the concat demuxer must
                # not rewrite packets (it would put the H.264 header into keyframes).
                lst.write_text("ffconcat version 1.0\n" + "".join(f"file '{m.name}'\n" for _, _, m in chunks),
                               encoding="utf-8")
                cmd = [self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                       "-f", "concat", "-safe", "0", "-auto_convert", "0", "-i", str(lst),
                       "-map", "0:v:0", "-c", "copy", "-metadata", f"comment={comment}",
                       "-video_track_timescale", str(TIMEBASE_HZ)]
                in_tick = (tb_in / fps) if tb_in else 0.0
                if real_tick is not None and in_tick > 0:
                    # Put every frame time on the rate the camera really ran
                    # at. round(PTS/in_tick) is the frame's own position on the
                    # nominal grid it was encoded on, taken from the packet's
                    # PTS and not from a packet counter: with B-frames the
                    # packets arrive in decode order, so counting them would
                    # scramble the times. time_base makes the filter emit the
                    # new times in microseconds instead of the chunks' 1 ms.
                    # FFmpeg 9's Matroska stream-copy path keeps the input
                    # stream timebase. Assign packet values in those ticks;
                    # asking setts for microseconds produces timestamps a
                    # thousand times too large in that stream.
                    native_packet_ticks = self.version_tuple and self.version_tuple >= (9, 0)
                    output_tick = (tb_in / real_fps) if native_packet_ticks else real_tick
                    prefix = "setts=" if native_packet_ticks else f"setts=time_base=1/{TIMEBASE_HZ}:"
                    cmd += ["-bsf:v",
                            f"{prefix}pts=round(round(PTS/{in_tick:.9f})*{output_tick:.9f}):"
                            f"dts=round(round(DTS/{in_tick:.9f})*{output_tick:.9f}):"
                            f"duration=round({output_tick:.9f})"]
                elif real_tick is not None:
                    log.warning(f"Join {root.name}: the chunks report no timebase; the joined file keeps "
                                f"the nominal {fps:g} fps instead of the measured "
                                f"{real_fps:.6f} fps. The exact frame times are in the metadata CSV.")
                    real_tick = None
                if codec == "H265":
                    cmd += ["-tag:v", "hvc1"]          # what Windows / Apple players expect in MP4
                if fmt == "mp4":
                    cmd += ["-movflags", "+faststart"]
                cmd += ["-f", fmt, str(tmp)]
                self._set_state(f"joining {root.name}: copying", root.name)
                self._run_to_end(cmd, ff_log)
                # 3. the joined file must hold exactly the same packets, in order
                self._set_state(f"joining {root.name}: checking", root.name)
                got, ed, pts, tb_out = self._packet_hashes(tmp, root, ff_log)
                if len(got) != total:
                    raise RuntimeError(f"joined file has {len(got)} frames, expected {total}")
                if got != want:
                    i = next(k for k, (a, b) in enumerate(zip(got, want, strict=False)) if a != b)
                    raise RuntimeError(f"joined file differs from the chunks at frame {i}")
                if not ed:
                    raise RuntimeError("joined file has no codec header")
                # In the JOINED file's own timebase, whatever the muxer made of
                # it (Matroska re-quantises to 1 ms; MP4 keeps the timescale).
                # Matroska quantizes lossy video packet times to milliseconds.
                # Check within that container precision, still rejecting a
                # missing, duplicate or out-of-grid frame.
                tick_tolerance = (max(1.0, tb_out / 1000.0) if self.version_tuple and self.version_tuple >= (9, 0)
                                  and codec != "FFV1" else 1.0)
                self._check_pts(pts, exact_tick=(tb_out / real_fps) if (real_fps and tb_out) else None,
                                tolerance=tick_tolerance)
                method = ("stream copy (no re-encode) of the verified chunks; every packet hash of the "
                          "joined file equals the chunks' packet hashes in order; identical codec headers; "
                          "one evenly spaced presentation time per frame"
                          + (f", at the frame rate measured from the camera's own clock "
                             f"({real_fps:.6f} fps)" if real_fps else ""))
                if mixed:
                    method = "MIXED ENCODERS: fallback approved before the first chunk; " + method
            else:
                # MIXED: the chunks carry different codec headers. Each chunk is put
                # in Annex-B form with ITS OWN headers in front of every keyframe
                # (stream copy, no re-encode), joined, and every frame time is put
                # on the exact 1/fps grid. Proven by decoding the whole joined file:
                # every decoded frame must equal the frame verified in its chunk.
                work.mkdir(exist_ok=True)
                bsf = "hevc_mp4toannexb" if codec == "H265" else "h264_mp4toannexb"
                ts_files = []
                for stem, _ch, mkv in chunks:
                    self._check_shutdown()
                    self._set_state(f"joining {root.name}: preparing {stem}", root.name)
                    ts = work / f"{stem}.ts"
                    self._run_to_end([self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                                      "-i", str(mkv), "-map", "0:v:0", "-c", "copy", "-bsf:v", bsf,
                                      "-f", "mpegts", str(ts)], ff_log)
                    ts_files.append(ts)
                lst.write_text("ffconcat version 1.0\n" + "".join(f"file '{work.name}/{t.name}'\n" for t in ts_files),
                               encoding="utf-8")
                # 90 kHz: the timebase of the MPEG-TS the mixed path goes
                # through. Snapped to the measured rate where the camera clock
                # gave one, so the joined file does not drift either.
                in_tick = 90000.0 / fps
                tick = 90000.0 / (real_fps or fps)
                snap = (f"setts=pts=round(round(PTS/{in_tick:.6f})*{tick:.6f}):"
                        f"dts=round(round(DTS/{in_tick:.6f})*{tick:.6f}):duration=round({tick:.6f})")
                cmd = [self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                       "-f", "concat", "-safe", "0", "-i", str(lst), "-map", "0:v:0", "-c", "copy",
                       "-bsf:v", snap, "-video_track_timescale", "90000",
                       # in-band headers that change inside the stream: hev1 / avc3
                       "-tag:v", "hev1" if codec == "H265" else "avc3",
                       "-metadata", f"comment={comment}", "-metadata", "title=MIXED ENCODERS - see comment",
                       "-movflags", "+faststart", "-f", "mp4", str(tmp)]
                self._set_state(f"joining {root.name}: copying", root.name)
                self._run_to_end(cmd, ff_log)
                self._set_state(f"joining {root.name}: decoding every frame to check", root.name)
                want = []
                for stem, ch, mkv in chunks:
                    want += self._decoded_md5s(root, stem, mkv, int(ch["verified_frames"]), ff_log, pixel_format)
                got, _ed, _, _tb = self._frame_md5s(tmp, root, ff_log, pixel_format)
                if len(got) != total:
                    raise RuntimeError(f"joined file decodes to {len(got)} frames, expected {total}")
                if got != want:
                    i = next(k for k, (a, b) in enumerate(zip(got, want, strict=False)) if a != b)
                    raise RuntimeError(f"joined file decodes differently from the verified chunks at frame {i}")
                _h, _e, pts, tb_out = self._packet_hashes(tmp, root, ff_log)
                self._check_pts(pts, exact_tick=(tb_out / (real_fps or fps)) if tb_out else tick)
                method = ("MIXED ENCODERS: stream copy (no re-encode) of the verified chunks, each with its "
                          "own codec headers in-band; frame times on the exact grid of the frame rate "
                          + (f"measured from the camera clock ({real_fps:.6f} fps)" if real_fps
                             else f"set for the recording ({fps:g} fps)")
                          + "; the whole joined file decoded and every frame's MD5 equal to the frame "
                            "verified in its chunk")

            # 4. one metadata CSV for the whole recording
            rows = self._write_merged_csv(root, chunks, csv_tmp)

            fsync_file(tmp)
            os.replace(tmp, out)
            os.replace(csv_tmp, csv_out)
        except BaseException:
            for p in (tmp, csv_tmp):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
            raise
        finally:
            lst.unlink(missing_ok=True)
            shutil.rmtree(work, ignore_errors=True)

        joined = {
            "file": out.name,
            "metadata_csv": csv_out.name,
            "codec": codec,
            "frames": total,
            "fps": fps,
            "measured_fps": real_fps,
            "video_frame_rate": real_fps or fps,
            **self._write_timing_outputs(root, timing, fps),
            "metadata_rows": rows,
            "bytes": out.stat().st_size,
            "chunks": [s for s, _, _ in chunks],
            "mixed_encoders": mixed,
            "segments": segments,
            "method": method,
            "ffmpeg": self.version_line,
            "seconds": round(time.monotonic() - t0, 1),
            "joined_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        if mixed:
            joined["mixed_approved_by"] = fallback.get("approved_by")
            joined["mixed_reason"] = fallback.get("reason")
            joined["warning_file"] = MIXED_WARNING_FILE
            self._write_mixed_warning(root, joined, fallback)
        summary["joined"] = joined
        atomic_write_json(root / "recording_summary.json", stamp(summary))
        self._join_cleanup(root, joined)
        try:
            if ff_log.exists() and not re.search(rb"\n[^#]", b"\n" + ff_log.read_bytes()):
                ff_log.unlink()
        except OSError:
            pass
        with self.lock:
            self.stats.joined_sessions += 1
        if mixed:
            log.warning(f"JOINED {root.name} with MIXED ENCODERS: {total:,} frames -> {out.name} "
                        f"({mib(joined['bytes']):,.1f} MiB); every frame decoded and checked. Read "
                        f"'{MIXED_WARNING_FILE}' in the recording folder.")
            self.post("joined_mixed", root=str(root), file=out.name)
        else:
            log.info(f"JOINED {root.name}: {total:,} frames -> {out.name} ({mib(joined['bytes']):,.1f} MiB), "
                     f"every packet checked | chunk videos deleted | {joined['seconds']:.0f} s")

    def _session_timing(self, root: Path, chunks, fps: float) -> dict:
        """What the camera's clock says about this session, read from the
        chunk metadata CSVs before they are merged. Never raises: a joined
        video at the nominal rate is better than no joined video."""
        self._timing_table = None
        try:
            paths = [root / f"{stem}_metadata.csv" for stem, _, _ in chunks]
            tab = read_frame_table([p for p in paths if p.exists()])
            res = analyse_frame_timing(tab, fps)
            self._timing_table = tab
            if res.get("measured_fps"):
                log.info(f"Camera clock for {root.name}: measured {res['measured_fps']:.6f} fps "
                         f"({res['drift_vs_nominal_ppm']:+.0f} ppm vs the nominal {fps:g}), "
                         f"{res['frames_missing']} frame(s) missing. The joined file gets the "
                         "measured rate.")
            else:
                log.warning(f"No usable camera timestamps for {root.name}; the joined file keeps the "
                            f"nominal {fps:g} fps and its clock will drift with the camera's.")
            return res
        except Exception as exc:
            log.warning(f"Frame-timing analysis of {root.name} failed ({exc}); "
                        "joining at the nominal frame rate.")
            return {}

    def _write_timing_outputs(self, root: Path, res: dict, fps: float) -> dict:
        """timing_report.txt / .json and the Matroska v2 timestamp file, from
        the table already read for the join. Never raises."""
        out = {}
        try:
            tab = getattr(self, "_timing_table", None)
            if tab is None or not res:
                return out
            res = dict(res)
            res["recording"] = root.name
            ts_path = root / f"{root.name}_timestamps_v2.txt"
            n = write_timestamps_v2(ts_path, tab)
            res["timestamps_v2_file"] = ts_path.name if n else None
            atomic_write_json(root / "timing_report.json", stamp(res))
            (root / "timing_report.txt").write_text(timing_report_text(root, res), encoding="utf-8")
            if n and not res.get("cfr_ok", True):
                (root / REAL_TIMESTAMPS_FILE).write_text(real_timestamps_readme(root, res), encoding="utf-8")
                log.warning(f"{root.name}: the capture was NOT constant-rate "
                            f"({'; '.join(res.get('problems') or [])}). The video's own clock is a regular "
                            f"grid at {res.get('measured_fps') or fps:.6f} fps; the exact per-frame times "
                            f"are in {root.name}_metadata.csv and {ts_path.name}. "
                            f"Read '{REAL_TIMESTAMPS_FILE}'.")
            out = {"timing_report": "timing_report.json",
                   "timestamps_v2_file": res.get("timestamps_v2_file"),
                   "measured_fps": res.get("measured_fps"),
                   "drift_vs_nominal_ppm": res.get("drift_vs_nominal_ppm"),
                   "frames_missing": res.get("frames_missing"),
                   "constant_rate": res.get("cfr_ok")}
        except Exception as exc:
            log.warning(f"Could not write the timing report for {root.name}: {exc}")
        finally:
            self._timing_table = None
        return out

    @staticmethod
    def _segments(chunks) -> list[dict]:
        """Consecutive frame ranges made with the same encoder settings."""
        segs, start = [], 0
        for stem, ch, _ in chunks:
            n = int(ch["verified_frames"])
            codec = ch.get("codec") or "FFV1"
            enc = ch.get("encoder") or CODECS[codec]["lib"]
            label = encoder_label(codec, enc, ch.get("preset") or "", ch.get("crf") if ch.get("crf") is not None else 0)
            if segs and segs[-1]["label"] == label:
                segs[-1]["last_frame"] = start + n - 1
                segs[-1]["chunks"].append(stem)
            else:
                segs.append({"first_frame": start, "last_frame": start + n - 1, "encoder": enc,
                             "gpu": is_gpu_encoder(enc), "preset": ch.get("preset"), "quality": ch.get("crf"),
                             "label": label, "chunks": [stem]})
            start += n
        return segs

    def _check_pts(self, pts: list[int], exact_tick: float | None, tolerance: float = 1.0):
        sp = sorted(pts)
        if len(set(sp)) != len(sp):
            raise RuntimeError("joined file has frames with the same presentation time")
        if len(sp) < 3:
            return
        d = np.diff(np.asarray(sp, dtype=np.int64))
        if exact_tick is not None:
            if np.abs(d - exact_tick).max() > tolerance:
                raise RuntimeError(f"joined file frame times are not on the 1/fps grid "
                                   f"(steps {d.min()}..{d.max()}, expected {exact_tick:g})")
            return
        med = float(np.median(d))
        if med <= 0 or d.min() < 0.5 * med or d.max() > 1.5 * med:
            raise RuntimeError(f"joined file has irregular frame times (step {d.min()}..{d.max()}, median {med:g})")

    def _frame_md5s(self, video: Path, work: Path, ff_log: Path, pixel_format: str = "Mono8"):
        """MD5 of every decoded frame in its canonical RAW pixel layout."""
        out = work / ".framemd5_dec.tmp"
        out.unlink(missing_ok=True)
        try:
            self._run_to_end([self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                              "-threads", str(self.threads), "-i", str(video), "-map", "0:v:0",
                              *self.fps_mode_args, "-pix_fmt", pixel_spec(pixel_format).ffmpeg_pix_fmt,
                              "-f", "framemd5", str(out)], ff_log)
            return parse_framemd5(out)
        finally:
            out.unlink(missing_ok=True)

    def _decoded_md5s(self, root: Path, stem: str, mkv: Path, n: int, ff_log: Path,
                      pixel_format: str = "Mono8") -> list[str]:
        p = root / f"{stem}{DECODED_MD5_SUFFIX}"
        if p.exists():
            got = [x.strip() for x in p.read_text(encoding="ascii").splitlines() if x.strip()]
            if len(got) == n:
                return got
        got, _e, _p, _tb = self._frame_md5s(mkv, root, ff_log, pixel_format)
        if len(got) != n:
            raise RuntimeError(f"{stem}: decodes to {len(got)} frames, {n} were verified")
        return got

    def _write_mixed_warning(self, root: Path, joined: dict, fallback: dict):
        lines = [
            "THIS RECORDING MIXES TWO VIDEO ENCODERS",
            "=======================================",
            "",
            f"Recording : {root.name}",
            f"Video     : {joined['file']}  ({joined['frames']} frames, {joined['fps']:g} fps)",
            "",
            "The graphics chip (GPU) stopped encoding during this recording, so the",
            "rest was encoded on the CPU. NO FRAME WAS LOST: every frame was saved first",
            "and every frame of the video was checked against the camera data.",
            "",
            "What differs between the parts: compression detail. Both are visually",
            "lossless; noise is smoothed slightly differently. For analyses that compare",
            "pixel noise or very fine texture across the boundary, treat the parts",
            "separately. Positions, shapes, brightness and timing are unaffected.",
            "",
            "Parts (frame numbers = session_frame_index in the metadata CSV):",
        ]
        for s in joined["segments"]:
            lines.append(f"  frames {s['first_frame']:>9} - {s['last_frame']:<9} {s['label']}")
        lines += [
            "",
            f"Switched at : {fallback.get('from_chunk')}  ({fallback.get('utc')})",
            f"Approved by : {fallback.get('approved_by')}",
            f"GPU error   : {fallback.get('reason')}",
            "",
            "The metadata CSV has the encoder of every frame (column 'encoder').",
        ]
        try:
            (root / MIXED_WARNING_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError as exc:
            log.error(f"Could not write {MIXED_WARNING_FILE}: {exc}")

    def _write_merged_csv(self, root: Path, chunks, out_tmp: Path) -> int:
        rows = offset = 0
        with open(out_tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(["session_frame_index", "chunk", "encoder", "encoder_quality", "decoded_md5", *CSV_HEADER])
            for stem, ch, _ in chunks:
                n = int(ch["verified_frames"])
                codec = ch.get("codec") or "FFV1"
                enc = ch.get("encoder") or CODECS[codec]["lib"]
                quality = "" if ch.get("crf") is None else f"{float(ch['crf']):g}"
                dp = root / f"{stem}{DECODED_MD5_SUFFIX}"
                dec = ([x.strip() for x in dp.read_text(encoding="ascii").splitlines() if x.strip()]
                       if dp.exists() else [])
                if len(dec) != n:
                    dec = [""] * n
                got = 0
                p = root / f"{stem}_metadata.csv"
                if p.exists():
                    with open(p, newline="", encoding="utf-8", errors="replace") as cf:
                        r = csv.reader(cf)
                        header = next(r, None) or []
                        if "chunk_frame_index" in header:
                            ix = header.index("chunk_frame_index")
                            for row in r:
                                if len(row) != len(header):
                                    continue        # torn last line after a crash
                                try:
                                    k = int(row[ix])
                                except ValueError:
                                    continue
                                if 0 <= k < n:
                                    vals = dict(zip(header, row, strict=False))
                                    w.writerow([offset + k, stem, enc, quality, dec[k],
                                                *(vals.get(c, "") for c in CSV_HEADER)])
                                    got += 1
                if got != n:
                    log.warning(f"{stem}: metadata CSV has {got} rows for {n} frames "
                                "(CSV incomplete after a crash?); merged as it is.")
                offset += n
                rows += got
            f.flush()
            os.fsync(f.fileno())
        return rows

    def _join_cleanup(self, root: Path, joined: dict):
        out = root / joined["file"]
        if not out.exists() or out.stat().st_size != joined.get("bytes"):
            log.critical(f"{root.name}: joined file {out.name} is missing or has the wrong size; "
                         "the chunk videos are NOT deleted.")
            return
        for stem in joined.get("chunks", []):
            for p in (root / f"{stem}.mkv", root / f"{stem}_metadata.csv", root / f"{stem}{DECODED_MD5_SUFFIX}"):
                try:
                    p.unlink(missing_ok=True)
                except OSError as exc:
                    log.warning(f"Could not delete {p.name} after joining: {exc}")

    def _write_error_manifest(self, job: ChunkJob, exc):
        p = job.staging_dir / f"{job.stem}.VIDEO_ERROR.txt"
        try:
            with open(p, "a", encoding="utf-8") as f:
                f.write(
                    f"{datetime.now().isoformat(timespec='seconds')} attempt {job.attempt}: {exc}\n"
                    f"RAW retained: {job.raw_path}\n"
                )
        except Exception:
            pass
