"""OS-level advisory locks that die with their process (plan §7.4).

`acquire_instance_lock(path)` opens (creating if needed) `path` and takes an exclusive, non-blocking lock on
it. It returns a `Lock` the caller keeps for as long as it owns the resource, or `None` when another process
(or another open handle in this process) holds it. The OS drops the lock when the holder exits, crashes or
loses power, so a stale lock file never blocks anyone: whoever finds the file *and* can lock it knows its
owner is gone.

Used for the `.recording_active` marker (held for the whole recording; recovery tries the lock before it
touches a folder) and for the per-camera "in use" lock that stops a second camrec from opening a camera.
"""

from __future__ import annotations

import os
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class Lock:
    """An exclusive lock on one file, held until `release()` (or process exit)."""

    def __init__(self, path: Path, fh):
        self.path = Path(path)
        self._fh = fh

    @property
    def held(self) -> bool:
        return self._fh is not None

    def write_text(self, text: str) -> None:
        """Replace the lock file's content (owner details for humans); the lock stays held."""
        fh = self._fh
        if fh is None:
            raise RuntimeError(f"{self.path}: lock already released")
        fh.seek(0)
        fh.truncate()
        fh.write(text.encode("utf-8"))
        fh.flush()

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if os.name == "nt":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            fh.close()

    def __enter__(self) -> Lock:
        return self

    def __exit__(self, *exc) -> None:
        self.release()

    def __del__(self):  # pragma: no cover - safety net only
        try:
            self.release()
        except Exception:
            pass


def acquire_instance_lock(path: Path | str) -> Lock | None:
    """Take the exclusive lock on `path` without waiting. None = someone else holds it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fh = open(path, "a+b")      # noqa: SIM115 - the handle IS the lock and lives in the Lock object
    except PermissionError:
        return None                 # Windows: the holder's open handle forbids even opening it
    try:
        if os.name == "nt":
            fh.seek(0)
            # Byte 0 only; locking past EOF is allowed, so an empty file works too.
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return Lock(path, fh)


def is_locked(path: Path | str) -> bool:
    """True when another holder has the lock on `path` right now (a missing file is not locked)."""
    path = Path(path)
    if not path.exists():
        return False
    lock = acquire_instance_lock(path)
    if lock is None:
        return True
    lock.release()
    return False
