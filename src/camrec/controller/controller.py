"""The Controller: the one API both the Qt GUI and the headless CLI drive (plan §5.1).

    ctl = Controller(output_dir=..., env=rig.env)
    sess = ctl.open_session(vendor="basler")
    cam = sess.add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration="00:00:05", codec="FFV1")
    cam.start(); res = cam.wait_finished(timeout=60)
    ctl.close()

It owns what v5.4's App owned: the drivers, the one encode service every camera shares, the mixed-encoder
decision (asked non-modally, once per session) and the start-up recovery scan.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from camrec.controller.decisions import Decision, DecisionQueue, PendingAnswer
from camrec.controller.encoding import EncodeService
from camrec.controller.session import Session
from camrec.core import config as C
from camrec.core.ffmpeg import detect_ffmpeg_tools
from camrec.core.log import log
from camrec.core.util import sanitize_name
from camrec.drivers import base, get_driver
from camrec.platform.compat import available_ram_bytes


def default_output_dir() -> Path:
    """Where sessions go unless the user chose a folder: ~/Documents/Camrec on every OS.

    It is a normal, persistent user folder (never a temporary one), so RAW chunks that are waiting for
    encoding survive a crash or restart until camrec finishes them or the user discards them.
    """
    import platformdirs
    try:
        documents = Path(platformdirs.user_documents_dir())
    except Exception:  # noqa: BLE001 - a broken desktop configuration falls back to the home folder
        documents = Path.home() / "Documents"
    if not str(documents).strip() or documents == Path(".") or is_cloud_synced(documents):
        # OneDrive often redirects Documents; its sync and "free up space" must never touch RAW video,
        # so use the local ~/Documents instead.
        documents = Path.home() / "Documents"
    return documents / "Camrec"


CLOUD_FOLDERS = ("onedrive", "dropbox", "google drive", "googledrive", "icloud", "icloud drive", "box")


def is_cloud_synced(path: Path | str) -> bool:
    """True when `path` lies inside a known cloud-sync folder (OneDrive, Dropbox, Google Drive, iCloud)."""
    return any(part.lower().split(" - ")[0] in CLOUD_FOLDERS or part.lower().startswith("onedrive")
               for part in Path(path).parts)


def saved_output_dir() -> Path:
    """The folder chosen in the GUI (or `camrec settings`), else the default."""
    try:
        from camrec.settings import store
        value = store.load().get("output_dir")
    except Exception:  # noqa: BLE001 - an unreadable settings file never blocks recording
        value = ""
    return Path(value).expanduser() if value else default_output_dir()


def remember_output_dir(path: Path | str) -> None:
    from camrec.settings import store
    settings = store.load()
    settings.set("output_dir", str(Path(path)))
    store.save(settings)


NATIVE_VENDORS = ("basler", "flir")


def enumerate_devices(env: Mapping[str, str], driver=None) -> list[base.DeviceInfo]:
    """Every camera the drivers can see: the fake rig's when one is configured, else each native SDK's."""
    driver = driver or (lambda vendor: get_driver(vendor, env))
    if env.get("CAMREC_FAKE_RIG"):
        return driver("fake").enumerate()
    devices: list[base.DeviceInfo] = []
    for vendor in NATIVE_VENDORS:
        try:
            devices += driver(vendor).enumerate()
        except (NotImplementedError, ImportError, base.DriverError) as exc:
            log.info(f"{vendor} driver not available: {exc}")
    return devices


class Controller:
    def __init__(self, output_dir: Path | str | None = None, env: Mapping[str, str] | None = None,
                 mixed_ask_timeout_s: float = C.MIXED_ASK_TIMEOUT_S):
        self.output_dir = Path(output_dir) if output_dir is not None else saved_output_dir()
        self.env: dict[str, str] = {**os.environ, **(env or {})}
        self.mixed_ask_timeout_s = mixed_ask_timeout_s
        self.sessions: list[Session] = []
        self.decisions = DecisionQueue()
        self.events: list[tuple[float, str, dict]] = []
        self.alerts = None
        self._drivers: dict[str, base.CameraDriver] = {}
        self._library = None
        self._lock = threading.RLock()
        self.closed = False
        self.tools: dict = {}
        self.encoder: EncodeService | None = None
        self.reload_tools()

    def reload_tools(self) -> bool:
        """Find FFmpeg again (after the user installed or chose it) and start the encoder if it was missing.

        Returns True when an encoder is available."""
        with self._lock:
            if self.encoder is not None:
                return True
            self.tools = detect_ffmpeg_tools()
            if self.tools.get("ffmpeg"):
                self.encoder = EncodeService(self.tools, pause_fn=self._encoder_should_pause,
                                             ask_mixed=self._ask_mixed, ask_mixed_nowait=self._ask_mixed_nowait,
                                             post_event=self.post_event)
                return True
        from camrec.install_help import ffmpeg_fix

        log.error(ffmpeg_fix().text())
        return False

    def reset_drivers(self) -> None:
        """Forget cached camera drivers so the next scan sees newly installed SDKs or plugged-in cameras."""
        import importlib
        importlib.invalidate_caches()
        with self._lock:
            old, self._drivers = self._drivers, {}
        for drv in old.values():
            close = getattr(drv, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:  # noqa: BLE001 - a stale driver must not block a rescan
                    pass

    # ------------------------------------------------------------------ drivers and devices

    def driver(self, vendor: str, route: str | None = None) -> base.CameraDriver:
        default_route = {"basler": "pylon", "flir": "gentl"}.get(vendor)
        key = vendor if route in (None, default_route) else f"{vendor}:{route}"
        with self._lock:
            drv = self._drivers.get(key)
            if drv is None:
                drv = self._drivers[key] = get_driver(vendor, self.env, route=route)
            return drv

    def library(self):
        """The camera model library (built-ins + the user library), loaded once per controller."""
        with self._lock:
            if self._library is None:
                from camrec.models.library import Library
                self._library = Library()
            return self._library

    def match_descriptor(self, info: base.DeviceInfo):
        """The descriptor for a camera; an ambiguous match records provisionally (the reason is kept)."""
        from camrec.models.probe import match_device
        m = match_device(info, self.library())
        if m.note:
            log.warning(f"{info.serial}: {m.note}")
        return m

    def enumerate(self) -> list[base.DeviceInfo]:
        """Every camera any driver can see (the fake rig, or the native SDKs)."""
        return enumerate_devices(self.env, self.driver)

    def camera_lock_path(self, info: base.DeviceInfo) -> Path:
        """Per-camera lock file, shared by every camrec process of this user on this PC."""
        scope = self.env.get("CAMREC_FAKE_RIG", "")
        tag = hashlib.sha1(scope.encode()).hexdigest()[:10] if scope else "hw"
        return (Path(tempfile.gettempdir()) / "camrec-locks" /
                f"{tag}-{sanitize_name(info.vendor)}-{sanitize_name(info.serial)}.lock")

    # ------------------------------------------------------------------ sessions

    def open_session(self, vendor: str, **kwargs: Any) -> Session:
        if self.closed:
            raise RuntimeError("the controller is closed")
        sess = Session(self, vendor, **kwargs)
        with self._lock:
            self.sessions.append(sess)
        return sess

    def recordings(self):
        return [rec for s in self.sessions for rec in s.recordings()]

    @staticmethod
    def auto_pool_bytes() -> int:
        avail = available_ram_bytes()
        if avail is None:
            return 512 * 1024 * 1024
        return int(min(C.POOL_AUTO_MAX_BYTES, avail * C.POOL_AUTO_FREE_RAM_FRACTION))

    # ------------------------------------------------------------------ encoder hooks

    def _encoder_should_pause(self) -> bool:
        return any(rec.encoder_should_pause() for rec in self.recordings() if rec.state == "recording")

    def _session_of(self, root: Path) -> Session | None:
        for s in self.sessions:
            if s.owns(root):
                return s
        return None

    def _mixed_decision(self, job) -> Decision:
        sess = self._session_of(job.final_dir)
        text = (f"The GPU encoder {job.encoder} failed on {job.final_dir.name}/{job.stem}. Encode the rest of the "
                "affected recordings on the CPU (the joined video is tagged MIXED-ENCODERS), try the GPU again, "
                "or keep the RAW and decide later?")
        queue = sess.decisions if sess is not None else self.decisions
        return queue.post("mixed_encoders", text, ("cpu", "gpu", "keep"), "cpu")

    def _ask_mixed(self, job, exc) -> tuple[str, str]:
        """The GPU failed on a chunk: ask once per session (non-modal), default to the CPU after a timeout."""
        d = self._mixed_decision(job)
        answer = d.wait(self.mixed_ask_timeout_s)
        return answer, d.answered_by

    def _ask_mixed_nowait(self, job, exc) -> PendingAnswer:
        """The same question without blocking the encoder: the job is parked until it is answered."""
        return PendingAnswer(self._mixed_decision(job), self.mixed_ask_timeout_s)

    def post_decision(self, kind: str, text: str, default: str, choices=None) -> Decision:
        choices = tuple(choices or (default,))
        if default not in choices:
            choices = (default, *choices)
        return self.decisions.post(kind, text, choices, default)

    def post_event(self, kind: str, **data: Any) -> None:
        with self._lock:
            self.events.append((time.time(), kind, data))
            del self.events[:-1000]
        if self.alerts is not None:
            severity = str(data.get("severity", "INFO"))
            self.alerts.submit(kind, severity, {k: v for k, v in data.items() if k != "severity"})

    def configure_alerts(self, *, webhook: str, min_severity: str = "ERROR") -> None:
        from camrec.tools.alerts import AlertService

        if self.alerts is not None:
            self.alerts.close()
        self.alerts = AlertService(webhook, min_severity)

    def flush_alerts(self) -> None:
        if self.alerts is not None:
            self.alerts.flush()

    # ------------------------------------------------------------------ lifetime

    def close(self, timeout: float = 600.0) -> None:
        """Stop every recording, wait for it to finish, then stop the encoder (unfinished RAW stays for
        `camrec recover`)."""
        if self.closed:
            return
        self.closed = True
        deadline = time.monotonic() + timeout
        for s in self.sessions:
            s.close(timeout=max(0.0, deadline - time.monotonic()))
        enc = self.encoder
        if enc is not None:
            while enc.pending() and time.monotonic() < deadline:
                time.sleep(0.2)
            enc.shutdown(kill=True)
        for drv in self._drivers.values():
            close = getattr(drv, "close", None)
            if close is not None:
                close()
        if self.alerts is not None:
            self.alerts.close()

    def __enter__(self) -> Controller:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
