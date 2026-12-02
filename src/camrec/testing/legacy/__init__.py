"""The v5.4 recorder, kept byte-identical in `v54.py`, and a headless runner for it.

Importing this package does not import `v54` (it pulls in tkinter, cv2 and pypylon); `run_v54` runs it in a
child process against `camrec.testing.fakepylon`.
"""

from camrec.testing.legacy.runner import run_v54

__all__ = ["run_v54"]
