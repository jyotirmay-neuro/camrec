"""Phase 2 / GUI completion, public distribution and licence gate, macOS best-effort (plan §8, §10.6)."""
import subprocess
import sys

import pytest

from helpers import REPO

pytestmark = pytest.mark.phase2


@pytest.fixture
def window(qtbot, controller, make_rig, camrec):
    ui = __import__("camrec.ui.app", fromlist=["x"])
    win = ui.create_main_window(controller(make_rig(2)))
    qtbot.addWidget(win)
    win.show()
    return win


@pytest.mark.gui
def test_diagnostics_view_gauges(window):
    from PySide6.QtWidgets import QWidget
    diag = window.findChild(QWidget, "diagnosticsView")
    assert diag is not None
    for gauge in ("bufferFill", "encoderBacklog", "diskFree", "usbErrors", "hostLatency"):
        assert diag.findChild(QWidget, f"gauge:{gauge}") is not None, gauge


@pytest.mark.gui
def test_setup_test_buttons(window):
    from PySide6.QtWidgets import QPushButton
    names = {b.objectName() for b in window.findChildren(QPushButton)}
    for t in ("testPulses", "testTtlInputs", "testExposureFeedback", "testSecondaryFollows"):
        assert any(n.startswith(t) for n in names), t


@pytest.mark.gui
def test_states_use_text_not_colour_only(window):
    from PySide6.QtWidgets import QLabel
    chips = [w for w in window.findChildren(QLabel) if w.objectName().startswith("stateChip:")]
    assert chips and all(c.text().strip() for c in chips)


# ---------------------------------------------------------------- distribution

def built_bundle(tmp_path):
    out = tmp_path / "bundle"
    if sys.platform == "win32":
        cmd = ["powershell", "-ExecutionPolicy", "Bypass", "-File",
               str(REPO / "packaging" / "windows" / "build_portable.ps1"),
               "-Out", str(out), "-NoInstaller", "-Public"]
    else:
        cmd = ["bash", str(REPO / "packaging" / "linux" / "build_tarball.sh"), "--out", str(out), "--public"]
    subprocess.run(cmd, check=True, capture_output=True, timeout=3600)
    return out


@pytest.mark.slow
def test_public_bundle_contains_no_gpl_ffmpeg_or_pylon(tmp_path):
    out = built_bundle(tmp_path)
    files = [p.as_posix().lower() for p in out.rglob("*")]
    assert not any("imageio_ffmpeg/binaries/" in f for f in files), "strip imageio-ffmpeg binaries"
    assert not any("/pypylon/" in f for f in files), "pypylon is installed from PyPI at first run"
    assert (out / "THIRD_PARTY_LICENSES").is_dir()
    assert not any(f.endswith(".cti") for f in files)


def test_licence_gate_rejects_gpl_only(camrec, tmp_path):
    gate = __import__("camrec.tools.licence_gate", fromlist=["x"])
    fake = tmp_path / "fake.dist-info"
    fake.mkdir()
    (fake / "METADATA").write_text("Metadata-Version: 2.4\nName: evil\nVersion: 1\nLicense-Expression: GPL-3.0-only\n")
    result = gate.scan([fake])
    assert not result.ok and "evil" in result.message


def test_licence_gate_accepts_current_lock(camrec):
    gate = __import__("camrec.tools.licence_gate", fromlist=["x"])
    result = gate.scan_lockfile(REPO / "requirements-lock" / "windows-py312.txt")
    assert result.ok, result.message


def test_no_vendor_binaries_in_repo():
    # Check publishable source, not an ignored local .venv where optional
    # camera packages may legitimately install a test GenTL producer.
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=REPO).decode().split("\0")
    bad = [REPO / name for name in tracked if name and
           (name.lower().endswith(".cti") or "spinnaker_python" in name.lower())]
    assert not bad, bad


@pytest.mark.macos_only
def test_doctor_macos(cli):
    proc = cli("doctor", "macos")
    out = proc.stdout.lower()
    assert "codesign" in out or "ffmpeg ok" in out
    assert "cannot hold" in out and "shutdown" in out


def test_first_run_ffmpeg_setup_sets_env(camrec, tmp_path, monkeypatch):
    fr = __import__("camrec.tools.first_run", fromlist=["x"])
    monkeypatch.setenv("CAMREC_CONFIG_DIR", str(tmp_path))
    plan = fr.ffmpeg_plan()
    assert plan.source in {"upstream_download", "system", "bundled_with_sources"}
    assert plan.source != "gyan_bundled"
