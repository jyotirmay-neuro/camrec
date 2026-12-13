"""Verify a sync pack's binary before invoking the board uploader."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from importlib import resources
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib


class FlashError(Exception):
    pass


def manifest(pack: str) -> dict:
    if pack not in {"synclink-avr", "synclink-rp2040"}:
        raise FlashError(f"unknown sync pack {pack!r}")
    resource = resources.files("camrec.resources").joinpath("firmware", pack, "manifest.toml")
    return tomllib.loads(resource.read_text(encoding="utf-8"))


def verify_firmware(pack: str, firmware: Path | None = None) -> tuple[Path, dict]:
    data = manifest(pack)
    binary = data.get("firmware", {})
    expected = binary.get("sha256")
    if not expected or len(expected) != 64:
        raise FlashError(f"{pack} has no verified firmware_sha256; compile and approve a release binary first")
    path = Path(firmware) if firmware is not None else Path(binary.get("path", ""))
    if not path.is_file():
        raise FlashError(f"firmware file {path} does not exist (expected sha256 {expected})")
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual.lower() != expected.lower():
        raise FlashError(f"firmware sha256 mismatch: expected {expected}, got {actual}; nothing was flashed")
    return path, data


def flash(pack: str, port: str, firmware: Path | None = None) -> str:
    path, data = verify_firmware(pack, firmware)
    if port.startswith("sim://"):
        return f"simulated flash verified: sha256 {data['firmware']['sha256']}"
    if pack == "synclink-rp2040":
        raise FlashError("RP2040 upload requires a qualified firmware image and uploader")
    cli = shutil.which("arduino-cli")
    if cli is None:
        raise FlashError("arduino-cli is needed to flash the verified binary")
    fqbn = data.get("fqbn", "arduino:avr:uno")
    proc = subprocess.run([cli, "upload", "--port", port, "--fqbn", fqbn, "--input-file", str(path)],
                          capture_output=True, text=True, check=False)
    if proc.returncode:
        raise FlashError(f"uploader failed ({proc.returncode}): {proc.stderr.strip()}")
    return proc.stdout.strip()
