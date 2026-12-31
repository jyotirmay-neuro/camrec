"""Exact, copy-and-paste fix instructions for missing software, for *this* camrec installation.

Every message names the Python that is running camrec, so the command works for a portable copy, the
Windows or Ubuntu installer, a virtual environment or a plain pip install alike. The GUI runs the same
commands from its "Check & fix" tab; the CLI prints them.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

BASLER_PACKAGES = ("pypylon>=26.8",)
FLIR_PACKAGES = ("harvesters>=1.4,<2",)
PIOPSIN_PACKAGES = ("piopsin[client] @ git+https://github.com/jyotirmay-neuro/piopsin",)
GENTL_CTI_FILE = "gentl_cti.txt"


def _quote(text: str) -> str:
    return f'"{text}"' if (not text or any(ch in text for ch in " <>|&^()[]")) else text


def python_exe() -> Path:
    return Path(sys.executable)


def embedded_runtime() -> bool:
    """True for the Windows portable copy and installer: an embedded Python that ignores pip's default target."""
    return any(python_exe().parent.glob("python3*._pth"))


def site_packages_target() -> Path:
    return python_exe().parent / "Lib" / "site-packages"


def needs_admin() -> bool:
    """The Ubuntu installer's runtime lives under /opt and belongs to root."""
    if os.name == "nt":
        return False
    try:
        return not os.access(python_exe().parent.parent, os.W_OK)
    except OSError:
        return True


def _program(path: Path) -> str:
    """The program part of a command line; PowerShell needs `&` before a quoted program path."""
    text = _quote(str(path))
    return f"& {text}" if os.name == "nt" and text.startswith('"') else text


def camrec_command(*args: str) -> str:
    """A command line (for PowerShell on Windows, a shell elsewhere) that runs camrec with this
    installation's own Python."""
    return " ".join([_program(python_exe()), "-m", "camrec", *(_quote(a) for a in args)])


def pip_install_args(packages: tuple[str, ...] | list[str]) -> list[str]:
    args = [str(python_exe()), "-m", "pip", "install", "--disable-pip-version-check"]
    if embedded_runtime():
        args += ["--target", str(site_packages_target())]
    return args + list(packages)


def pip_install_command(packages: tuple[str, ...] | list[str]) -> str:
    args = pip_install_args(packages)
    text = " ".join([_program(Path(args[0])), *(_quote(a) for a in args[1:])])
    return ("sudo " + text) if needs_admin() else text


def install_packages(packages: tuple[str, ...] | list[str], timeout: float = 900) -> tuple[bool, str]:
    """Run pip for this installation. Returns (ok, output tail). Never raises for a pip failure."""
    if needs_admin():
        return False, ("This installation is owned by the system administrator. Open a terminal and run:\n  "
                       + pip_install_command(packages))
    try:
        proc = subprocess.run(pip_install_args(packages), capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"pip could not run: {exc}"
    text = (proc.stdout + "\n" + proc.stderr).strip()
    tail = "\n".join(text.splitlines()[-15:])
    return proc.returncode == 0, tail


@dataclass(frozen=True)
class Fix:
    """What is wrong, and the exact steps to fix it."""

    problem: str
    steps: tuple[str, ...]

    def text(self) -> str:
        return self.problem + "\n" + "\n".join(f"  {i}. {s}" for i, s in enumerate(self.steps, 1))


def ffmpeg_fix() -> Fix:
    return Fix("FFmpeg is missing, so camrec cannot encode or verify video.",
               (f"Download it for camrec: {camrec_command('setup-ffmpeg', '--download')}",
                "Or, if FFmpeg is already installed, tell camrec where it is: "
                + camrec_command("setup-ffmpeg", "C:\\path\\to\\ffmpeg.exe" if os.name == "nt"
                                 else "/path/to/ffmpeg"),
                "In the camrec window you can do the same from the 'Check & fix' tab: "
                "'Download FFmpeg' or 'Choose FFmpeg...'."))


def basler_fix(detail: str = "") -> Fix:
    return Fix("Basler camera support (pypylon) is not installed" + (f" ({detail})" if detail else "") + ".",
               (f"Install it: {pip_install_command(BASLER_PACKAGES)}",
                "Or click 'Install Basler support' in the camrec 'Check & fix' tab.",
                "Restart camrec, then click 'Find cameras'."))


def flir_fix(detail: str = "") -> Fix:
    return Fix("Teledyne FLIR camera support is not ready" + (f" ({detail})" if detail else "") + ".",
               ("Install Teledyne FLIR's Spinnaker SDK (it includes the GenTL producer, a .cti file).",
                f"Install the Python bridge: {pip_install_command(FLIR_PACKAGES)}",
                "Tell camrec where the producer is: click 'Choose FLIR GenTL producer...' in 'Check & fix', "
                "or set CAMREC_GENTL_CTI to the full path of Spinnaker_GenTL.cti.",
                f"Check discovery: {camrec_command('doctor', 'flir')}"))


def piopsin_fix(detail: str = "") -> Fix:
    return Fix("PiOpsin network camera support is not installed" + (f" ({detail})" if detail else "") + ".",
               (f"Install it (needs Git): {pip_install_command(PIOPSIN_PACKAGES)}",
                "Or click 'Install PiOpsin support' in the camrec 'Check & fix' tab.",
                "Restart camrec, then click 'Find cameras'."))


def gentl_cti_file() -> Path:
    from camrec.paths import config_dir

    return config_dir() / GENTL_CTI_FILE


def save_gentl_cti(path: Path) -> Path:
    path = Path(path).expanduser().resolve()
    if not path.is_file() or path.suffix.lower() != ".cti":
        raise ValueError(f"Not a GenTL producer (.cti) file: {path}")
    target = gentl_cti_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(path) + "\n", encoding="utf-8")
    os.environ["CAMREC_GENTL_CTI"] = str(path)
    return target


def apply_gentl_cti() -> None:
    if os.environ.get("CAMREC_GENTL_CTI"):
        return
    target = gentl_cti_file()
    if target.is_file():
        path = Path(target.read_text(encoding="utf-8").strip())
        if path.is_file():
            os.environ["CAMREC_GENTL_CTI"] = str(path)
