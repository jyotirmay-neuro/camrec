"""Phase 1 / Qt GUI (replaces Tk) and the lab build (plan §8, §10.4, §13.1)."""
import re
import subprocess
import sys

import pytest

from helpers import REPO

pytestmark = pytest.mark.phase1


@pytest.fixture
def window(qtbot, controller, make_rig, camrec):
    ui = __import__("camrec.ui.app", fromlist=["x"])
    rig = make_rig(2)
    ctl = controller(rig)
    win = ui.create_main_window(ctl)
    qtbot.addWidget(win)
    win.show()
    return win


def find(win, name):
    from PySide6.QtWidgets import QWidget
    w = win.findChild(QWidget, name)
    assert w is not None, f"no widget named {name}"
    return w


@pytest.mark.gui
def test_record_view_shows_tiles(window):
    find(window, "recordView")
    find(window, "cameraTile:FAKE0001")
    find(window, "cameraTile:FAKE0002")


@pytest.mark.gui
def test_record_disabled_until_subject_set(window, qtbot):
    btn = find(window, "recordButton:FAKE0001")
    assert not btn.isEnabled()
    qtbot.keyClicks(find(window, "subjectId:FAKE0001"), "m1")
    assert btn.isEnabled()


@pytest.mark.gui
def test_duration_controls(window):
    mode = find(window, "durationMode:FAKE0001")
    assert [mode.itemText(i) for i in range(mode.count())] == ["Free run", "Fixed duration"]
    value = find(window, "durationValue:FAKE0001")
    assert value.property("maximumSeconds") == 24 * 3600
    assert value.property("defaultSeconds") == 5 * 3600


@pytest.mark.gui
def test_model_library_window_opens(window, qtbot):
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QApplication
    action = window.findChild(QAction, "actionModelLibrary")
    action.trigger()
    lib = next(w for w in QApplication.topLevelWidgets() if w.objectName() == "modelLibraryWindow")
    qtbot.waitUntil(lib.isVisible)
    assert "a2A2048-114umBAS" in lib.property("modelIds")


@pytest.mark.gui
def test_no_modal_for_non_blocking_decisions(window, qtbot):
    from PySide6.QtWidgets import QApplication
    window.controller.post_decision(kind="recovery_found", text="2 unfinished recordings", default="finish")
    qtbot.wait(200)
    assert QApplication.activeModalWidget() is None
    assert find(window, "decisionQueue").property("count") == 1


@pytest.mark.gui
def test_gui_does_not_import_tkinter(camrec):
    code = "import sys, camrec.ui.app; print('tkinter' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False", "the Qt GUI replaces Tk"


# ---------------------------------------------------------------- lab build: side by side with v5.4

@pytest.mark.windows_only
def test_installer_is_side_by_side_with_v54():
    install = (REPO / "packaging" / "windows" / "install.ps1").read_text(encoding="utf-8")
    code = re.sub(r"(?m)#.*$", "", install)                      # ignore comments
    assert "BaslerIRRecorder" not in code, "must not reuse v5.4's uninstall registry key"
    assert "BaslerRecorder" not in code, "must not default to, detect or remove v5.4's install folder"
    assert re.search(r"Uninstall\\+camrec", code), "own uninstall registry key"
    assert r"C:\camrec" in install or "C:\\\\camrec" in install, "own default install folder"


@pytest.mark.windows_only
@pytest.mark.slow
def test_portable_build_smoke(tmp_path):
    proc = subprocess.run(["powershell", "-ExecutionPolicy", "Bypass", "-File",
                           str(REPO / "packaging" / "windows" / "build_portable.ps1"),
                           "-Out", str(tmp_path / "camrec"), "-NoInstaller"],
                          capture_output=True, text=True, timeout=3600)
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-4000:]
    py = tmp_path / "camrec" / "runtime" / "python.exe"
    out = subprocess.run([str(py), "-m", "camrec", "--version"], capture_output=True, text=True)
    assert out.stdout.strip() == "camrec 0.1"
