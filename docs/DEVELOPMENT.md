# Contributing to camrec

This page is for people building or testing camrec from source. For a first
recording, start with the [README](../README.md).

## Set up a development environment

The project uses Python 3.12 and [uv](https://docs.astral.sh/uv/) for its
development environment. Create `.venv` in the repository directory.

**Windows (PowerShell)**

```powershell
uv venv --python 3.12 --managed-python .venv
uv pip install --python .venv\Scripts\python.exe -e ".[basler,gui,dev]"
```

**Linux**

```bash
uv venv --python 3.12 --managed-python .venv
uv pip install --python .venv/bin/python -e '.[basler,gui,linux,dev]'
```

**macOS**

```bash
uv venv --python 3.12 --managed-python .venv
uv pip install --python .venv/bin/python -e '.[basler,gui,dev]'
```

An editable installation picks up Python source changes without reinstalling
the project. Reinstall after changing dependencies or package metadata.

## Run checks

Run the commands with your environment's Python:

```text
python -m ruff check src tests basler_ir_recorder.py
python -m pytest tests/unit -q
python -m pytest tests/acceptance -m "phase1 and not slow" -q
```

Replace `python` with `.venv\Scripts\python.exe` on Windows or
`.venv/bin/python` on Linux and macOS. The acceptance tests use simulated
cameras and devices; they do not qualify a physical setup. To run the longer
package and recording checks, use:

```text
python -m pytest tests/acceptance -m phase1 -q
python -m pytest tests/acceptance -m phase2 -q
```

Before connecting camrec to a camera or SyncLink board for an experiment,
review the [hardware checks](HARDWARE_VALIDATION.md).
