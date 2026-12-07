# Development environment

All development and testing of camrec uses **one dedicated environment**: `.venv` at the repo root,
Python **3.12**, created with [uv](https://docs.astral.sh/uv/). Do not use conda
envs, the system Python or the v5.4 portable runtime for camrec work.

## Create it (once per machine)

Use uv's own (managed) Python, which bundles Tcl/Tk: v5.4, which the golden tests run, imports `tkinter`,
and Ubuntu's system Python 3.12 does not have it. `--managed-python` makes uv never pick a system Python.

Windows (PowerShell):

```powershell
uv venv --python 3.12 --managed-python .venv
uv pip install --python .venv\Scripts\python.exe -r requirements-dev.txt
```

Linux / macOS:

```bash
uv venv --python 3.12 --managed-python .venv
uv pip install --python .venv/bin/python -r requirements-dev.txt
```

Also install the package itself in editable mode. Use `.venv\Scripts\python.exe` on Windows and
`.venv/bin/python` on Linux or macOS:

```bash
uv pip install --python .venv/bin/python -e ".[basler,gui,dev]"
```

Add the `linux` extra on Linux. For a Mac recording installation from GitHub rather than a
development checkout, follow [INSTALL_MACOS.md](INSTALL_MACOS.md).

## Use it

```powershell
.venv\Scripts\python.exe -m pytest tests/acceptance -m "phase1 and not slow"
.venv\Scripts\python.exe -m pytest tests/acceptance -m phase1          # full Phase 1 gate
.venv\Scripts\python.exe -m ruff check .
```

Or activate it first (`.venv\Scripts\Activate.ps1` / `source .venv/bin/activate`) and drop the prefix.

`.venv/` is git-ignored. If it breaks, delete the folder and recreate it with the commands above.
