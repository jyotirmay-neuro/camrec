"""`camrec record --profile P --output DIR`: headless recording from a profile.

The profile is validated completely before anything is created or any camera is opened; an invalid profile
exits 2 with the offending key on stderr. Recording itself arrives in Phase 1 Task 6.
"""

from __future__ import annotations

import sys
from argparse import Namespace

from camrec.cli import EXIT_NOT_IMPLEMENTED
from camrec.errors import ProfileError
from camrec.settings.profiles import load_profile

EXIT_BAD_PROFILE = 2


def run(args: Namespace) -> int:
    try:
        load_profile(args.profile)
    except FileNotFoundError:
        print(f"camrec record: profile not found: {args.profile}", file=sys.stderr)
        return EXIT_BAD_PROFILE
    except ProfileError as exc:
        print(f"camrec record: invalid profile: {exc}", file=sys.stderr)
        return EXIT_BAD_PROFILE
    print("camrec record: the profile is valid; recording arrives in Phase 1 Task 6.", file=sys.stderr)
    return EXIT_NOT_IMPLEMENTED
