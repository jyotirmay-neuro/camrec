"""Where camrec keeps settings, logs and user data.

- pip installs: per-user platform folders (platformdirs), never inside the installed package.
- portable installs: next to the install, when `portable.txt` sits one level above the runtime folder
  (``<root>/runtime/python.exe``) or `CAMREC_PORTABLE` names the install root.
- tests: `CAMREC_CONFIG_DIR` overrides the config folder.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import platformdirs

APP = "camrec"
PORTABLE_MARKER = "portable.txt"


def portable_root() -> Path | None:
    """Install root of a portable build, or None for a normal (pip) install."""
    explicit = os.environ.get("CAMREC_PORTABLE")
    if explicit:
        return Path(explicit)
    candidate = Path(sys.executable).resolve().parent.parent
    if (candidate / PORTABLE_MARKER).is_file():
        return candidate
    return None


def config_dir() -> Path:
    root = portable_root()
    if root is not None:
        return root / "settings"
    override = os.environ.get("CAMREC_CONFIG_DIR")
    if override:
        return Path(override)
    return Path(platformdirs.user_config_dir(APP, appauthor=False))


def settings_file() -> Path:
    return config_dir() / "settings.json"


def log_dir() -> Path:
    root = portable_root()
    if root is not None:
        return root / "logs"
    return Path(platformdirs.user_log_dir(APP, appauthor=False))


def data_dir() -> Path:
    """User data: camera model library, firmware cache."""
    root = portable_root()
    if root is not None:
        return root / "data"
    return Path(platformdirs.user_data_dir(APP, appauthor=False))
