"""`python -m camrec` is the same as the `camrec` console script."""

import sys

from camrec.cli import main

if __name__ == "__main__":
    sys.exit(main())
