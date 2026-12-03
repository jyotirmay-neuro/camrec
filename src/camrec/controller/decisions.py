"""The non-modal decision queue (plan §5.1): questions the recorder needs a human for, asked once per
session, answered whenever someone gets to it. Nothing blocks a GUI thread; a worker that needs the answer
waits on the Decision itself, with a timeout and a safe default.

    d = session.post_decision("mixed_encoders", "GPU failed on FAKE0001 ...", choices=("cpu", "gpu", "keep"),
                              default="cpu")
    d.answer("cpu")          # from the GUI, CLI or a test
    d.wait(timeout=180)      # from the worker: the answer, or the default after the timeout
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field


@dataclass
class Decision:
    kind: str
    text: str
    choices: tuple[str, ...]
    default: str
    created: float = field(default_factory=time.time)
    answered_by: str = ""
    _answer: str | None = None
    _event: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def answered(self) -> bool:
        return self._event.is_set()

    @property
    def value(self) -> str | None:
        return self._answer

    def answer(self, choice: str, who: str = "user") -> None:
        if choice not in self.choices:
            raise ValueError(f"{self.kind}: {choice!r} is not one of {', '.join(self.choices)}")
        if self._event.is_set():
            return
        self._answer = choice
        self.answered_by = who
        self._event.set()

    def wait(self, timeout: float | None = None) -> str:
        """The answer; after `timeout` seconds unanswered, the default (recorded as answered by 'timeout')."""
        if not self._event.wait(timeout):
            self.answer(self.default, who=f"no answer within {timeout:.0f} s (default)")
        return self._answer  # type: ignore[return-value]


class PendingAnswer:
    """A worker's non-blocking view of a Decision: poll() -> None while open, else (answer, who); after
    `timeout_s` the default is taken (recorded as answered by the timeout)."""

    def __init__(self, decision: Decision, timeout_s: float):
        self.decision = decision
        self.deadline = time.monotonic() + timeout_s
        self.timeout_s = timeout_s

    def poll(self) -> tuple[str, str] | None:
        d = self.decision
        if not d.answered:
            if time.monotonic() < self.deadline:
                return None
            d.answer(d.default, who=f"no answer within {self.timeout_s:.0f} s (default)")
        return d.value, d.answered_by  # type: ignore[return-value]


class DecisionQueue(list):
    """A list of Decisions (what `Session.decisions` returns) with one question per session-wide kind."""

    def __init__(self, on_post: Callable[[Decision], None] | None = None):
        super().__init__()
        self._lock = threading.Lock()
        self._on_post = on_post

    def post(self, kind: str, text: str, choices: Sequence[str], default: str) -> Decision:
        """Return the open (or already answered) decision of this kind, or post a new one."""
        with self._lock:
            for d in self:
                if d.kind == kind:
                    return d
            d = Decision(kind=kind, text=text, choices=tuple(choices), default=default)
            self.append(d)
        if self._on_post is not None:
            self._on_post(d)
        return d

    def pending(self) -> list[Decision]:
        return [d for d in self if not d.answered]
