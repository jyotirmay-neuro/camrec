"""Logging setup: files, GUI queue, crash hooks (from v5.4).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import faulthandler
import logging
import logging.handlers
import os
import queue
import sys
import threading
from datetime import datetime
from pathlib import Path

from camrec.core.log import _GUI_LOG_QUEUE, LOG_DATEFMT, LOG_FORMAT, log


class _GuiQueueHandler(logging.Handler):
    def emit(self, record):
        try:
            _GUI_LOG_QUEUE.put_nowait(self.format(record))
        except queue.Full:
            pass
        except Exception:
            self.handleError(record)


def setup_logging(log_dir: Path, gui: bool) -> Path:
    global _FAULT_FILE
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = log_dir / f"session_{stamp}.log"

    log.setLevel(logging.INFO)
    log.propagate = False
    fmt = logging.Formatter(LOG_FORMAT, LOG_DATEFMT)

    fh = logging.handlers.RotatingFileHandler(
        path, maxBytes=50 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    log.addHandler(fh)

    if sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        log.addHandler(sh)

    if gui:
        gh = _GuiQueueHandler()
        gh.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%H:%M:%S"))
        log.addHandler(gh)

    # Hard crashes (segfault in a C extension) still leave a traceback.
    try:
        _FAULT_FILE = open(log_dir / "crash_faulthandler.log", "a", encoding="utf-8")
        _FAULT_FILE.write(f"\n=== session {stamp} pid={os.getpid()} ===\n")
        _FAULT_FILE.flush()
        faulthandler.enable(file=_FAULT_FILE, all_threads=True)
    except Exception:
        pass

    def _excepthook(exc_type, exc, tb):
        log.critical("UNHANDLED EXCEPTION", exc_info=(exc_type, exc, tb))

    def _thread_excepthook(args):
        name = args.thread.name if args.thread else "?"
        log.critical(
            f"UNHANDLED EXCEPTION in thread {name}",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook
    return path
