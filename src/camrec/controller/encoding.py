"""The Controller's encode service: v5.4's ChunkEncoder (camrec.core.encode_service) plus what the Controller
needs around it:

- `chunk_verified`, `joined` and `join_failed` events in the recording's events.csv / events.jsonl (through
  the live RAW writer while it runs, appended to the files afterwards);
- the contract summary (`results.finalize_summary`) as soon as a recording is joined, also when the join
  runs inside `camrec recover`;
- `busy_with(root)`: whether any chunk or join of that recording is still queued or running.

One instance per Controller (or per `recover` run), shared by every camera: one encoder at a time keeps the
disk free for the RAW writers (plan §7.2; the full per-camera invariants arrive in Task 10).
"""

from __future__ import annotations

import csv
import json
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path

from camrec.controller.results import finalize_summary, is_camrec_recording
from camrec.core.config import FAKE_GPU_ENCODER
from camrec.core.encode_service import ChunkEncoder, job_key
from camrec.core.frames import EventItem
from camrec.core.log import log
from camrec.core.raw_writer import event_record
from camrec.core.util import atomic_write_json, read_json, utc_iso_ns

EventSink = Callable[[EventItem], bool]
_append_lock = threading.Lock()


def append_event(root: Path, ev: EventItem) -> None:
    """Append one event to a recording's events.csv and events.jsonl (after its writer has closed them)."""
    root = Path(root)
    with _append_lock:
        try:
            csv_path = root / "events.csv"
            new = not csv_path.exists()
            with open(csv_path, "a", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(["system_time_utc", "system_time_ns", "event", "count", "detail"])
                w.writerow([utc_iso_ns(ev.system_time_ns), ev.system_time_ns, ev.kind, ev.count, ev.detail])
            with open(root / "events.jsonl", "a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(event_record(ev)) + "\n")
        except OSError as exc:
            log.error(f"{root.name}: could not append event {ev.kind}: {exc}")


class EncodeService(ChunkEncoder):
    def __init__(self, tools: dict, pause_fn=None, ask_mixed=None, mixed_policy: str = "keep",
                 post_event=None, ask_mixed_nowait=None):
        # set before the base class starts its worker thread
        self._sinks: dict[str, EventSink] = {}
        self._gpu_faults: dict[str, int] = {}       # recording root -> chunk index the fake GPU fails on
        self._version_faults: dict[str, int] = {}   # fake rig: chunk index with a simulated FFmpeg build change
        self._sinks_lock = threading.Lock()
        super().__init__(tools, pause_fn=pause_fn, post_event=post_event, ask_mixed=ask_mixed,
                         mixed_policy=mixed_policy, ask_mixed_nowait=ask_mixed_nowait)

    # -- events
    def attach(self, root: Path, sink: EventSink, gpu_fail_on_chunk: int | None = None,
               ffmpeg_version_change_on_chunk: int | None = None) -> None:
        """Route this recording's encoder events through `sink` (the live writer) while it accepts them.
        `gpu_fail_on_chunk` (fake rigs only): the fake GPU encoder fails on that chunk index."""
        with self._sinks_lock:
            self._sinks[job_key(root)] = sink
            if gpu_fail_on_chunk is not None:
                self._gpu_faults[job_key(root)] = int(gpu_fail_on_chunk)
            if ffmpeg_version_change_on_chunk is not None:
                self._version_faults[job_key(root)] = int(ffmpeg_version_change_on_chunk)

    def detach(self, root: Path) -> None:
        with self._sinks_lock:
            self._sinks.pop(job_key(root), None)

    def emit(self, root: Path, kind: str, detail: str = "", count: int = 1) -> None:
        ev = EventItem(kind, detail, count)
        with self._sinks_lock:
            sink = self._sinks.get(job_key(root))
        if sink is not None and sink(ev):
            return
        if is_camrec_recording(root):         # v5.4 folders are finished as they are, never annotated
            append_event(root, ev)

    # -- state
    def busy_with(self, root: Path) -> bool:
        """True while a chunk or the join of this recording is queued or running."""
        key = job_key(root)
        prefix = key + os.sep
        with self.lock:
            return any(k == "join:" + key or k.startswith(prefix) for k in self.known)

    # -- hooks around v5.4's worker
    def _process(self, job):
        if job.encoder == FAKE_GPU_ENCODER:
            with self._sinks_lock:
                fail = self._gpu_faults.get(job_key(job.final_dir))
            m = re.search(r"(\d+)$", job.stem)
            if fail is not None and m and int(m.group(1)) == fail:
                raise RuntimeError(f"fake GPU encoder failed on {job.stem} (rig fault gpu_fail_on_chunk={fail})")
        super()._process(job)
        with self._sinks_lock:
            changed_at = self._version_faults.get(job_key(job.final_dir))
        m = re.search(r"(\d+)$", job.stem)
        if changed_at is not None and m and int(m.group(1)) >= changed_at:
            info_path = job.final_dir / f"{job.stem}_info.json"
            info = read_json(info_path)
            if info:
                info["verification"]["ffmpeg"] = self.version_line + " (simulated build change)"
                atomic_write_json(info_path, info)
        self.emit(job.final_dir, "chunk_verified", job.stem)

    def _join(self, root):
        root = Path(root)
        try:
            super()._join(root)
        except Exception as exc:
            self.emit(root, "join_failed", str(exc)[:500])
            raise
        joined = (read_json(root / "recording_summary.json") or {}).get("joined") or {}
        if joined.get("file"):
            if not joined.get("verified"):
                self.emit(root, "joined", joined["file"])
            try:
                finalize_summary(root)
            except Exception as exc:
                log.error(f"{root.name}: could not finalize recording_summary.json: {exc}")
