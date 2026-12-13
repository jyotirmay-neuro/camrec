"""Bounded, asynchronous webhook delivery for recording events."""

from __future__ import annotations

import json
import queue
import threading
import urllib.request

_RANK = {"DEBUG": 0, "INFO": 1, "WARNING": 2, "ERROR": 3, "CRITICAL": 4}


class AlertService:
    def __init__(self, webhook: str, min_severity: str = "ERROR"):
        if not webhook.startswith(("http://", "https://")):
            raise ValueError("webhook must be an HTTP or HTTPS URL")
        if min_severity not in _RANK:
            raise ValueError("unknown alert severity")
        self.webhook = webhook
        self.min_severity = min_severity
        self.pending: queue.Queue[dict | None] = queue.Queue(maxsize=1000)
        self.failures: list[str] = []
        self.worker = threading.Thread(target=self._run, name="camrec-alerts", daemon=True)
        self.worker.start()

    def submit(self, event: str, severity: str, data: dict) -> None:
        if _RANK.get(severity, 1) < _RANK[self.min_severity]:
            return
        try:
            self.pending.put_nowait({"event": event, "severity": severity, **data})
        except queue.Full:
            self.failures.append("alert queue is full")

    def _run(self) -> None:
        while True:
            payload = self.pending.get()
            try:
                if payload is None:
                    return
                body = json.dumps(payload).encode("utf-8")
                request = urllib.request.Request(
                    self.webhook, data=body, method="POST",
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=3) as response:
                    if not 200 <= response.status < 300:
                        self.failures.append(f"webhook returned HTTP {response.status}")
            except Exception as exc:  # noqa: BLE001 - alerts cannot interrupt acquisition
                self.failures.append(str(exc))
            finally:
                self.pending.task_done()

    def flush(self, timeout: float = 5.0) -> bool:
        with self.pending.all_tasks_done:
            return self.pending.all_tasks_done.wait_for(
                lambda: self.pending.unfinished_tasks == 0, timeout=timeout)

    def close(self) -> None:
        self.flush()
        try:
            self.pending.put_nowait(None)
        except queue.Full:
            self.failures.append("alert worker did not drain before close")
            return
        self.worker.join(timeout=5)
