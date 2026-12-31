"""The window with a (simulated) PiOpsin network camera."""

from __future__ import annotations

import secrets
import time

import pytest

pytest.importorskip("piopsin")

from piopsin.faults import FaultProxy  # noqa: E402
from piopsin.server.service import CameraService, Config  # noqa: E402
from piopsin.sim import SimSource  # noqa: E402

from camrec import capacity, vendors  # noqa: E402
from camrec.commands.doctor import diagnose  # noqa: E402
from camrec.controller import Controller  # noqa: E402
from camrec.core.util import host_ns  # noqa: E402
from camrec.install_help import PIOPSIN_PACKAGES, pip_install_command  # noqa: E402


@pytest.fixture
def camera():
    source = SimSource(serial=secrets.token_hex(4).upper(), width=128, height=96, model="OV9281-M/Pi4")
    service = CameraService(source, Config(host="127.0.0.1", port=0, discovery=False, name="cage-3"))
    service.start()
    proxy = FaultProxy(service.port)
    yield source, service, proxy
    proxy.close()
    service.close()


@pytest.fixture
def window(qtbot, monkeypatch, tmp_path, camera):
    from camrec.ui.app import create_main_window

    monkeypatch.setattr("camrec.controller.camera_session.available_ram_bytes", lambda: 16 << 30)
    monkeypatch.setenv("CAMREC_PIOPSIN_HOSTS", f"127.0.0.1:{camera[2].port}")
    # Other tests switch on Basler's camera emulator for the whole process; it must not be recorded here.
    monkeypatch.setattr("camrec.vendors.NATIVE_VENDORS", ("piopsin",))
    ctl = Controller(output_dir=tmp_path / "out")
    w = create_main_window(ctl)
    qtbot.addWidget(w)
    w.show()
    yield w
    camera[2].restore()
    ctl.close(timeout=30)


@pytest.mark.gui
def test_tile_preview_and_stream_choice(qtbot, window, camera):
    from PySide6.QtWidgets import QComboBox, QLabel

    source, service, _proxy = camera
    view = window.record_view
    assert view.vendor_selector.currentText() == "PiOpsin"
    [tile] = view.tiles
    title = tile.findChild(QLabel, f"cameraTitle:{source.serial}")
    assert title.text() == f"PiOpsin OV9281-M/Pi4  ·  {source.serial}"
    assert title.toolTip() == "cage-3"
    choice = window.setup_view.findChild(QComboBox, f"setup:streamFormat:{source.serial}")
    assert choice.currentData() == "lossless"
    choice.setCurrentIndex(choice.findData("raw"))
    tile.preview_button.click()
    qtbot.waitUntil(lambda: tile.preview.pixmap() is not None and not tile.preview.pixmap().isNull(), timeout=10000)
    assert service.stream.applied["stream_format"] == "raw"
    time.sleep(1.0)
    frame = tile._preview_handle.retrieve(1.0)
    assert host_ns() - frame.meta.host_ns_at_capture < 0.5e9, "the preview shows the present"
    frame.release()
    tile.stop_preview()
    qtbot.waitUntil(lambda: service.stream is None, timeout=5000)


@pytest.mark.gui
def test_outage_is_explained_while_recording(qtbot, window, camera):
    _source, _service, proxy = camera
    [tile] = window.record_view.tiles
    tile.subject.setText("m1")
    tile.mode.setCurrentIndex(0)
    tile.record.click()
    assert tile.status.text() == "Recording", tile.status.text()
    rec = tile.camera.recording
    qtbot.waitUntil(lambda: rec.stats.acquired > 20, timeout=10000)
    proxy.cut(refuse=True)
    qtbot.waitUntil(lambda: "unreachable" in tile.status.text() and "keeps recording" in tile.status.text(),
                    timeout=10000)
    tile.stop.click()
    qtbot.waitUntil(lambda: "waiting for its last frames" in tile.status.text(), timeout=5000)
    assert tile.stop.text() == "Stop waiting" and tile.stop.isEnabled()
    proxy.restore()
    qtbot.waitUntil(lambda: tile.status.text() == "Verified", timeout=60000)
    assert rec.result.summary["frames"]["missing"] == 0
    assert tile.stop.text() == "Stop"


def _cam(fmt, link, **kw):
    return {"serial": "A", "width": 1456, "height": 1088, "fps": 30, "bytes_per_pixel": 1,
            "network": {"stream_format": fmt, "link_bytes_s": link}, **kw}


@pytest.mark.parametrize("fmt, link, fps, level", [
    ("raw", 25e6, 10, "ok"), ("raw", 25e6, 15, "warn"), ("raw", 25e6, 30, "red"),
    ("lossless", 25e6, 20, "ok"), ("h264", 25e6, 60, "ok"), ("raw", None, 5, "warn")])
def test_network_verdict(fmt, link, fps, level):
    v = capacity.network_verdict([_cam(fmt, link, fps=fps)])
    assert (v.resource, v.level, v.refuse) == ("network", level, False), v.message


def test_network_verdict_suggests_a_rate_that_fits():
    v = capacity.network_verdict([_cam("raw", 25e6)])
    assert "at most 13 fps" in v.message and "lossless" in v.message
    assert capacity.network_verdict([_cam("raw", 25e6, fps=12.6)]).level == "ok"


def test_other_cameras_have_no_network_verdict():
    assert capacity.network_verdict([{"serial": "B", "width": 10, "height": 10, "fps": 1}]) is None


def test_planned_camera_measures_the_link(tmp_path, camera):
    source, _service, proxy = camera
    ctl = Controller(output_dir=tmp_path / "out", env={"CAMREC_PIOPSIN_HOSTS": f"127.0.0.1:{proxy.port}"})
    try:
        cam = ctl.open_session(vendor="piopsin").add_camera(source.serial, "m1")
        assert cam.planned_camera()["network"]["link_bytes_s"] > 1e6
    finally:
        ctl.close()


def test_doctor(monkeypatch, camera):
    source, _service, proxy = camera
    monkeypatch.setenv("CAMREC_PIOPSIN_HOSTS", f"127.0.0.1:{proxy.port}")
    lines = []
    assert diagnose("piopsin", lines.append) == 0
    text = "\n".join(lines)
    assert f"OV9281-M/Pi4 serial {source.serial} (cage-3)" in text and "MB/s" in text


def test_install_command_is_quoted_for_a_shell():
    assert '"piopsin[client] @ git+https://github.com/jyotirmay-neuro/piopsin"' in pip_install_command(PIOPSIN_PACKAGES)


def test_every_vendor_has_a_driver_route():
    assert vendors.default_route("basler") == "pylon" and vendors.default_route("flir") == "gentl"
    assert vendors.label("piopsin") == "PiOpsin" and vendors.default_route("nobody") is None
