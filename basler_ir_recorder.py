"""Compatibility shim: the v5.4 entry point now runs camrec.

The v5.4 program itself is kept byte-identical in src/camrec/testing/legacy/v54.py. Launchers and scripts
that call `basler_ir_recorder.py` (START/CHECK .bat files, `--self-check`, `--recover`, ...) keep working;
old flags are translated to camrec subcommands.
"""

import sys
from pathlib import Path

try:
    from camrec.cli import main
except ImportError:  # running from a source checkout without `pip install -e .`
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    from camrec.cli import main

if __name__ == "__main__":
    sys.exit(main())
