"""Child-process entry point of `run_v54` (kept separate so `-m` does not re-import the runner)."""

import sys

from camrec.testing.legacy.runner import main

if __name__ == "__main__":
    sys.exit(main())
