"""Shared helpers for the headless subcommands."""

from __future__ import annotations

import logging
from argparse import Namespace
from pathlib import Path

from camrec import paths
from camrec.core.log import log


def headless_logging(args: Namespace, console_level: int = logging.WARNING) -> Path | None:
    """Log to the per-user log folder (or --log-dir) and, at `console_level`, to stderr. Never raises."""
    from camrec.core.logs import setup_logging
    try:
        path = setup_logging(Path(args.log_dir) if getattr(args, "log_dir", None) else paths.log_dir(), gui=False)
    except OSError:
        return None
    for h in log.handlers:
        if type(h) is logging.StreamHandler:
            h.setLevel(console_level)
    return path
