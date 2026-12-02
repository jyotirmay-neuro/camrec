"""Shared fixtures for the hardware-free acceptance suites.

These suites are written before the code (docs/testing/ACCEPTANCE_CONTRACT.md). Until `camrec` exists,
every test fails through the `camrec` fixture with "camrec is not built yet".
"""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest

from helpers import run_cli  # noqa: E402  (shared with tests)

REPO = Path(__file__).resolve().parents[2]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

MARKERS = {
    "phase1": "Phase 1 acceptance gate",
    "phase2": "Phase 2 acceptance gate",
    "slow": "takes more than 60 s",
    "gui": "needs Qt (runs offscreen)",
    "windows_only": "runs only on Windows",
    "linux_only": "runs only on Linux",
    "macos_only": "runs only on macOS",
    "posix_only": "runs only on Linux/macOS",
    "needs_gentl": "needs CAMREC_TEST_GENTL_CTI and CAMREC_TEST_GENTL_SERIAL",
    "needs_samples": "needs CAMREC_TEST_SAMPLES",
    "needs_gpu_encoder": "needs a real VAAPI/VideoToolbox encoder",
}


def pytest_configure(config):
    for name, text in MARKERS.items():
        config.addinivalue_line("markers", f"{name}: {text}")


def pytest_collection_modifyitems(config, items):
    plat = sys.platform
    for item in items:
        if "windows_only" in item.keywords and plat != "win32":
            item.add_marker(pytest.mark.skip(reason="Windows only"))
        if "linux_only" in item.keywords and not plat.startswith("linux"):
            item.add_marker(pytest.mark.skip(reason="Linux only"))
        if "macos_only" in item.keywords and plat != "darwin":
            item.add_marker(pytest.mark.skip(reason="macOS only"))
        if "posix_only" in item.keywords and plat == "win32":
            item.add_marker(pytest.mark.skip(reason="POSIX only"))
        if "needs_gentl" in item.keywords and not os.environ.get("CAMREC_TEST_GENTL_CTI"):
            item.add_marker(pytest.mark.skip(reason="set CAMREC_TEST_GENTL_CTI to run"))
        if "needs_samples" in item.keywords and not os.environ.get("CAMREC_TEST_SAMPLES"):
            item.add_marker(pytest.mark.skip(reason="set CAMREC_TEST_SAMPLES to run"))


# --------------------------------------------------------------------------- package access

def _import(name: str):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.split(".")[0] == "camrec":
            pytest.fail(f"camrec is not built yet ({exc})", pytrace=False)
        raise


@pytest.fixture
def camrec():
    return _import("camrec")


@pytest.fixture
def testing(camrec):
    return _import("camrec.testing")


@pytest.fixture
def controller_mod(camrec):
    return _import("camrec.controller")


@pytest.fixture
def errors(camrec):
    return _import("camrec.errors")


@pytest.fixture
def models(camrec):
    return _import("camrec.models")


@pytest.fixture
def capacity(camrec):
    return _import("camrec.capacity")


@pytest.fixture
def synclink(camrec):
    return _import("camrec.sync.synclink")


# --------------------------------------------------------------------------- rigs and runs

BASLER_A2A = dict(vendor="basler", model="a2A2048-114umBAS", width=64, height=48, fps=30.0,
                  pixel_format="Mono8", tick_hz=1e9, interface="usb3", scan_type="areascan")


@pytest.fixture
def make_rig(testing, tmp_path):
    """make_rig(n=1, **overrides) -> FakeRig with n a2A2048 cameras FAKE0001..; or cameras=[specs]."""
    def _make(n: int = 1, cameras=None, **rig_kwargs):
        if cameras is None:
            cameras = [testing.FakeCameraSpec(serial=f"FAKE{i + 1:04d}", **BASLER_A2A) for i in range(n)]
        rig_kwargs.setdefault("clock", "virtual")
        rig_kwargs.setdefault("workdir", tmp_path / "rig")
        return testing.FakeRig(cameras=cameras, **rig_kwargs)
    return _make


@pytest.fixture
def controller(controller_mod, tmp_path):
    made = []

    def _make(rig, output_dir=None):
        ctl = controller_mod.Controller(output_dir=output_dir or (tmp_path / "out"), env=rig.env)
        made.append(ctl)
        return ctl
    yield _make
    for ctl in made:
        ctl.close()


@pytest.fixture
def cli(camrec):
    return run_cli
