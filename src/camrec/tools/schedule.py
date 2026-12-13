"""Local daily start/stop schedule for one configured camera."""

from __future__ import annotations

import threading
from datetime import datetime, time, timedelta


def parse_schedule(value: dict) -> tuple[time, time, float]:
    if not isinstance(value, dict) or value.get("repeat") != "daily":
        raise ValueError("schedule needs repeat = daily")
    try:
        start = time.fromisoformat(value["start_at"])
        stop = time.fromisoformat(value["stop_at"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("schedule needs start_at and stop_at local times") from exc
    start_s = start.hour * 3600 + start.minute * 60 + start.second
    stop_s = stop.hour * 3600 + stop.minute * 60 + stop.second
    seconds = (stop_s - start_s) % 86400
    if seconds <= 0:
        raise ValueError("schedule stop_at must follow start_at within 24 hours")
    return start, stop, float(seconds)


def schedule_camera(camera, value: dict) -> None:
    start, _, seconds = parse_schedule(value)
    from camrec.testing.rig import FakeRig

    previous = getattr(camera, "_schedule_cancel", None)
    if previous is not None:
        previous.set()
    cancel = threading.Event()
    camera._schedule_cancel = cancel
    rig = FakeRig.from_env(camera.session.controller.env)
    if rig is not None and rig.clock == "virtual":
        fired = False

        def crossed(before: datetime, after: datetime) -> None:
            nonlocal fired
            if fired or cancel.is_set() or camera.session.closed:
                return
            target = datetime.combine(before.date(), start)
            if target <= before:
                target += timedelta(days=1)
            if before < target <= after:
                fired = True
                camera.configure(duration=timedelta(seconds=seconds))
                camera.start()

        rig.on_virtual_time(crossed)
        return

    def worker() -> None:
        while not cancel.is_set() and not camera.session.closed:
            now = datetime.now()
            target = datetime.combine(now.date(), start)
            if target <= now:
                target += timedelta(days=1)
            if cancel.wait(max(0.0, (target - now).total_seconds())):
                return
            if camera.session.closed:
                return
            try:
                camera.configure(duration=timedelta(seconds=seconds))
                camera.start()
                camera.wait_finished(timeout=seconds + 600)
            except Exception:  # noqa: BLE001 - next day's schedule remains eligible
                pass

    threading.Thread(target=worker, name=f"Schedule-{camera.serial}", daemon=True).start()
