"""Run slow work (pip, downloads, checks, recovery) off the Qt thread and deliver the result back to it."""

from __future__ import annotations

import threading
import traceback
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal, Slot


class _Bridge(QObject):
    finished = Signal(object, object)       # result, error
    message = Signal(str)


class Task:
    """One background call. `on_done(result, error)` and `on_message(text)` run on the Qt thread."""

    _alive: set[Task] = set()

    def __init__(self, fn: Callable[..., Any], on_done: Callable[[Any, BaseException | None], None],
                 on_message: Callable[[str], None] | None = None, name: str = "camrec-task"):
        self.bridge = _Bridge()
        self.bridge.finished.connect(self._done, Qt.ConnectionType.QueuedConnection)
        if on_message is not None:
            self.bridge.message.connect(on_message, Qt.ConnectionType.QueuedConnection)
        self._fn = fn
        self._on_done = on_done
        self.thread = threading.Thread(target=self._run, name=name, daemon=True)
        Task._alive.add(self)
        self.thread.start()

    def say(self, text: str) -> None:
        """Send a progress line to the Qt thread (safe from the worker)."""
        self.bridge.message.emit(str(text))

    def _run(self) -> None:
        try:
            result = self._fn(self)
        except BaseException as exc:  # noqa: BLE001 - every failure is shown to the user
            exc.__camrec_traceback__ = traceback.format_exc()
            self.bridge.finished.emit(None, exc)
            return
        self.bridge.finished.emit(result, None)

    @Slot(object, object)
    def _done(self, result, error) -> None:
        Task._alive.discard(self)
        self._on_done(result, error)

    def running(self) -> bool:
        return self.thread.is_alive()


def run_task(fn: Callable[[Task], Any], on_done: Callable[[Any, BaseException | None], None],
             on_message: Callable[[str], None] | None = None, name: str = "camrec-task") -> Task:
    return Task(fn, on_done, on_message, name)
