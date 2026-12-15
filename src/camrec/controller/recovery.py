"""Finding and finishing unfinished recordings (`camrec recover`, and the GUI's start-up scan).

- Discovery is recursive, at most 3 folder levels below the given path (output -> session -> recording ->
  raw_staging), and also accepts a recording folder or a raw_staging folder itself. v5.4 and v4 layouts are
  found too.
- A recording whose `raw_staging/.recording_active` is locked by its owner is live: it is skipped entirely —
  nothing in it is read, moved, encoded or deleted. A marker nobody holds is stale (crash, power cut) and is
  removed before the folder is finished (plan §7.4).
- Every pending RAW chunk is encoded and verified, every finished recording joined; camrec recordings get the
  contract summary (`results.finalize_summary`).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from camrec.controller.encoding import EncodeService
from camrec.controller.results import finalize_summary, is_camrec_recording
from camrec.core.config import ACTIVE_MARKER, STAGING_DIRNAME
from camrec.core.ffmpeg import detect_ffmpeg_tools
from camrec.core.log import log
from camrec.core.recovery import job_from_staged_raw, join_precheck
from camrec.core.util import read_json
from camrec.platform import acquire_instance_lock

MAX_DEPTH = 3
MIXED_POLICY = {"ask": "console", "cpu": "cpu", "keep": "keep"}


def _is_recording_root(d: Path) -> bool:
    return ((d / "session.json").is_file() or (d / STAGING_DIRNAME).is_dir()
            or any(d.glob("chunk_*.raw")) or any(d.glob("chunk_*_info.json")))


def discover(path: Path | str, max_depth: int = MAX_DEPTH) -> list[Path]:
    """Recording folders at `path` or up to `max_depth` levels below it."""
    path = Path(path)
    if path.name == STAGING_DIRNAME:
        path = path.parent
    found: list[Path] = []

    def walk(d: Path, depth: int) -> None:
        if _is_recording_root(d):
            found.append(d)
            return                  # a recording does not contain recordings
        if depth >= max_depth:
            return
        try:
            subdirs = sorted(p for p in d.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            return
        for sub in subdirs:
            walk(sub, depth + 1)

    if path.is_dir():
        walk(path, 0)
    return found


def is_live(root: Path) -> bool:
    """True while the recording's owner holds its lock (it is still recording)."""
    marker = Path(root) / STAGING_DIRNAME / ACTIVE_MARKER
    if not marker.exists():
        return False
    lock = acquire_instance_lock(marker)
    if lock is None:
        return True
    lock.release()
    return False


def clear_stale_marker(root: Path) -> bool:
    """Remove a `.recording_active` nobody holds. False if the recording turned out to be live."""
    marker = Path(root) / STAGING_DIRNAME / ACTIVE_MARKER
    if not marker.exists():
        return True
    lock = acquire_instance_lock(marker)
    if lock is None:
        return False
    lock.release()
    try:
        marker.unlink(missing_ok=True)
    except OSError as exc:
        log.warning(f"{root.name}: could not remove the stale {ACTIVE_MARKER}: {exc}")
    return True


@dataclass
class RecoverReport:
    recordings: list[Path] = field(default_factory=list)
    live: list[Path] = field(default_factory=list)
    chunks_queued: int = 0
    joins_queued: int = 0
    verified_chunks: int = 0
    video_errors: int = 0
    joined: int = 0
    join_errors: int = 0
    remaining_raw: list[Path] = field(default_factory=list)
    unjoined: list[Path] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.remaining_raw and not self.join_errors and not self.unjoined


def pending_raw(root: Path) -> list[Path]:
    root = Path(root)
    return sorted([*root.glob(f"{STAGING_DIRNAME}/chunk_*.raw"), *root.glob("chunk_*.raw")])


DISCARDED_MARKER = "RAW_DISCARDED.txt"


def needs_recovery(root: Path) -> bool:
    """A finished-by-crash recording: RAW still waiting for encoding, or chunks not joined yet."""
    root = Path(root)
    if pending_raw(root):
        return True
    if (root / DISCARDED_MARKER).is_file() and not any(root.glob("chunk_*.mkv")):
        return False            # the user discarded its RAW and nothing encoded is left to join
    return bool(join_precheck(root)[0] or (is_camrec_recording(root) and not _joined(root)))


def unfinished(path: Path | str) -> list[Path]:
    """Recordings under `path` that camrec must still finish (live recordings are excluded)."""
    path = Path(path)
    if not path.exists():
        return []
    return [root for root in discover(path) if not is_live(root) and needs_recovery(root)]


def discard_raw(root: Path) -> list[Path]:
    """Delete the RAW chunks of one stopped recording, on the user's explicit request only.

    The encoded video and metadata already in the folder are kept. A live recording is never touched.
    Returns the files removed."""
    root = Path(root)
    if is_live(root):
        raise RuntimeError(f"{root.name} is still recording; its RAW data is in use")
    removed = []
    for raw in pending_raw(root):
        raw.unlink()
        removed.append(raw)
    staging = root / STAGING_DIRNAME
    if staging.is_dir():
        clear_stale_marker(root)
        try:
            staging.rmdir()
        except OSError:
            pass                  # metadata CSV/info files stay for the timing report
    from datetime import datetime

    with open(root / DISCARDED_MARKER, "a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now().isoformat(timespec='seconds')}: the user discarded {len(removed)} RAW "
                 f"chunk(s) that were never encoded: {', '.join(p.name for p in removed) or 'none'}\n")
    log.info(f"{root}: discarded {len(removed)} RAW chunk(s) at the user's request")
    return removed


def _joined(root: Path) -> bool:
    return bool(((read_json(root / "recording_summary.json") or {}).get("joined") or {}).get("file"))


def recover(path: Path | str, mixed: str = "ask", encoder: EncodeService | None = None,
            progress: Callable[[str], None] | None = None, poll_s: float = 0.5) -> RecoverReport:
    """Finish every unfinished recording under `path` (live recordings are left alone)."""
    say = progress or (lambda msg: log.info(msg))
    rep = RecoverReport()
    roots = discover(path)
    todo: list[Path] = []
    for root in roots:
        if is_live(root):
            rep.live.append(root)
            say(f"live recording, not touched: {root}")
            continue
        rep.recordings.append(root)
        if needs_recovery(root):
            todo.append(root)

    own = encoder is None
    if todo and own:
        tools = detect_ffmpeg_tools()
        if not tools.get("ffmpeg"):
            from camrec.install_help import ffmpeg_fix

            raise RuntimeError(ffmpeg_fix().text())
        encoder = EncodeService(tools, mixed_policy=MIXED_POLICY.get(mixed, "keep"))
    start = encoder.snapshot() if encoder is not None else None
    try:
        if encoder is not None:
            with encoder.lock:
                encoder.declined.clear()        # asked again: an explicit recover overrides 'decide later'
        for root in todo:
            if not clear_stale_marker(root):
                rep.live.append(root)
                continue
            raws = pending_raw(root)
            for raw in raws:
                try:
                    if encoder.submit(job_from_staged_raw(raw)):
                        rep.chunks_queued += 1
                except Exception as exc:  # noqa: BLE001 - one bad chunk never stops the others
                    log.error(f"recover: {raw}: {exc}")
            if not raws and encoder.submit_join(root):
                rep.joins_queued += 1
            say(f"{root}: {len(raws)} RAW chunk(s) queued" + ("" if raws else ", join queued"))
        if encoder is not None and own:
            while encoder.pending():
                time.sleep(poll_s)
    finally:
        if encoder is not None and own:
            encoder.shutdown(kill=True)
    if encoder is not None and start is not None:
        st = encoder.snapshot()
        rep.verified_chunks = st.verified_chunks - start.verified_chunks
        rep.video_errors = st.video_errors - start.video_errors
        rep.joined = st.joined_sessions - start.joined_sessions
        rep.join_errors = st.join_errors - start.join_errors
    for root in rep.recordings:
        if root in rep.live:
            continue
        rep.remaining_raw += pending_raw(root)
        if _joined(root):
            finalize_summary(root)         # also completes a summary a crash interrupted
        elif any(root.glob("chunk_*.mkv")) or is_camrec_recording(root):
            rep.unjoined.append(root)
    return rep
