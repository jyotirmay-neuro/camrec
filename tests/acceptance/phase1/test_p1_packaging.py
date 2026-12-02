"""Phase 1 / Foundations: package, version, entry points, lazy imports, legacy CLI aliases."""
import json
import subprocess
import sys
import tomllib
import venv

import pytest

from helpers import REPO

pytestmark = pytest.mark.phase1


def test_version_is_0_1(camrec):
    assert camrec.__version__ == "0.1"


def test_cli_version(cli):
    proc = cli("--version", check=True)
    assert proc.stdout.strip() == "camrec 0.1"


def test_pyproject_metadata():
    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    proj = data["project"]
    assert proj["name"] == "camrec"
    assert proj["license"] == "BSD-3-Clause"                      # PEP 639 expression
    assert "LICENSE" in proj["license-files"]
    assert not any(c.startswith("License ::") for c in proj.get("classifiers", []))
    assert "version" in proj.get("dynamic", [])
    assert proj["scripts"]["camrec"]
    assert proj["gui-scripts"]["camrec-gui"]
    for extra in ("basler", "gui", "linux", "dev"):
        assert extra in proj["optional-dependencies"], extra


@pytest.mark.parametrize("module", ["camrec", "camrec.cli", "camrec.controller"])
def test_core_imports_are_gui_free(module, camrec):
    code = (f"import sys, {module}; bad = [m for m in ('tkinter', 'PySide6', 'PySide6.QtWidgets') "
            f"if m in sys.modules]; print(','.join(bad))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "", f"{module} imports GUI toolkits: {out.stdout}"


def test_self_check_json_without_hardware(cli, make_rig):
    rig = make_rig(1)
    proc = cli("self-check", "--json", env=rig.env)
    data = json.loads(proc.stdout)
    assert {"checks", "services"} <= data.keys()
    assert all(c["state"] in {"ok", "warn", "fail"} for c in data["checks"])
    assert proc.returncode == (1 if any(c["state"] == "fail" for c in data["checks"]) else 0)


@pytest.mark.parametrize("legacy,new", [
    (["--self-check"], ["self-check"]),
    (["--timing-report", "{dir}"], ["timing-report", "{dir}"]),
])
def test_legacy_flags_are_aliases(cli, make_rig, tmp_path, legacy, new):
    rig = make_rig(1)
    fmt = [a.replace("{dir}", str(tmp_path)) for a in legacy]
    old = cli(*fmt, env=rig.env)
    assert "deprecated" in old.stderr.lower()
    fmt_new = [a.replace("{dir}", str(tmp_path)) for a in new]
    assert old.returncode == cli(*fmt_new, env=rig.env).returncode


def test_shim_runs_new_cli():
    """basler_ir_recorder.py at the repo root is a shim to camrec.cli:main (START/CHECK .bat keep working)."""
    proc = subprocess.run([sys.executable, str(REPO / "basler_ir_recorder.py"), "--version"],
                          capture_output=True, text=True)
    assert proc.stdout.strip() == "camrec 0.1"


def test_settings_and_logs_go_to_user_dirs(camrec, tmp_path, monkeypatch):
    paths = __import__("camrec.paths", fromlist=["x"])
    monkeypatch.delenv("CAMREC_PORTABLE", raising=False)
    site = REPO / "src"
    assert not str(paths.settings_file()).startswith(str(site)), "settings must not live in the package"
    assert not str(paths.log_dir()).startswith(str(site))


@pytest.mark.slow
def test_wheel_builds_and_installs_in_clean_venv(tmp_path):
    subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "-w", str(tmp_path / "dist"),
                    str(REPO)], check=True, capture_output=True)
    wheels = list((tmp_path / "dist").glob("camrec-0.1-*.whl"))
    assert len(wheels) == 1
    venv.create(tmp_path / "v", with_pip=True)
    py = tmp_path / "v" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    subprocess.run([str(py), "-m", "pip", "install", str(wheels[0])], check=True, capture_output=True)
    out = subprocess.run([str(py), "-m", "camrec", "--version"], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "camrec 0.1"
    res = subprocess.run([str(py), "-c", "import importlib.resources as r; "
                          "print(r.files('camrec').joinpath('resources/schemas').is_dir())"],
                         capture_output=True, text=True, check=True)
    assert res.stdout.strip() == "True", "resources must ship inside the wheel"
