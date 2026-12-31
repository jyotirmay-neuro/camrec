"""Command-line interface: `camrec <subcommand>`.

Each subcommand's implementation lives in its own module and is imported only when that subcommand runs,
so `import camrec.cli` stays light and never pulls in a GUI toolkit. A subcommand whose module does not
exist yet exits with EXIT_NOT_IMPLEMENTED.
"""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from camrec import __version__

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NOT_IMPLEMENTED = 3

# subcommand -> "module:function"; the function takes the parsed argparse.Namespace and returns an exit code.
HANDLERS: dict[str, str] = {
    "self-check": "camrec.commands.self_check:run",
    "record": "camrec.commands.record:run",
    "recover": "camrec.commands.recover:run",
    "check": "camrec.commands.check:run",
    "timing-report": "camrec.commands.timing_report:run",
    "bench": "camrec.commands.bench:run",
    "settings": "camrec.commands.settings:run",
    "models": "camrec.commands.models:run",
    "doctor": "camrec.commands.doctor:run",
    "flash": "camrec.commands.flash:run",
    "align": "camrec.commands.align:run",
    "export-nwb": "camrec.commands.export_nwb:run",
    "offload": "camrec.commands.offload:run",
    "setup-ffmpeg": "camrec.commands.setup_ffmpeg:run",
}

# v5.4 flags kept as aliases (plan §10.2): flag -> (subcommand, number of positional values it takes)
LEGACY_FLAGS: dict[str, tuple[str, int]] = {
    "--self-check": ("self-check", 0),
    "--recover": ("recover", 1),
    "--timing-report": ("timing-report", 1),
    "--bench": ("bench", 1),
}
GLOBAL_OPTIONS_WITH_VALUE = ("--log-dir",)


def translate_legacy(argv: Sequence[str]) -> tuple[list[str], str]:
    """Rewrite v5.4-style flags into subcommands. Returns (argv, warning); warning is "" if nothing changed."""
    argv = list(argv)
    if not any(tok in LEGACY_FLAGS for tok in argv):
        return argv, ""
    global_opts: list[str] = []
    sub: list[str] = []
    rest: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in GLOBAL_OPTIONS_WITH_VALUE and i + 1 < len(argv):
            global_opts += argv[i:i + 2]
            i += 2
            continue
        if tok in LEGACY_FLAGS and not sub:
            name, nvalues = LEGACY_FLAGS[tok]
            sub = [name, *argv[i + 1:i + 1 + nvalues]]
            i += 1 + nvalues
            continue
        rest.append(tok)
        i += 1
    flag = next(tok for tok in argv if tok in LEGACY_FLAGS)
    warning = (f"camrec: '{flag}' is deprecated; use 'camrec {LEGACY_FLAGS[flag][0]}' instead "
               "(the old flag keeps working).")
    return global_opts + sub + rest, warning


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="camrec", description="Behaviour-video recorder for machine-vision cameras.")
    parser.add_argument("--version", action="version", version=f"camrec {__version__}")
    parser.add_argument("--log-dir", help="write logs here instead of the per-user log folder")
    subs = parser.add_subparsers(dest="command", metavar="<command>")

    p = subs.add_parser("self-check", help="check this PC, cameras, ffmpeg and OS services")
    p.add_argument("--json", action="store_true")
    p.add_argument("--cameras", type=int, help="include a note about capacity for N cameras")

    p = subs.add_parser("record", help="record headless from a profile")
    p.add_argument("--profile", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--json", action="store_true", help="print one JSON line per finished recording")

    p = subs.add_parser("recover", help="finish unfinished recordings (RAW not yet encoded or joined)")
    p.add_argument("path")
    p.add_argument("--mixed", choices=("ask", "cpu", "keep"), default="ask")

    p = subs.add_parser("check", help="verify recordings and print verdicts")
    p.add_argument("path")
    p.add_argument("--json", action="store_true")

    p = subs.add_parser("timing-report", help="write timing_report.txt/.json for recordings")
    p.add_argument("path")

    p = subs.add_parser("bench", help="try codec settings on real footage")
    p.add_argument("source")
    p.add_argument("--frames", type=int, default=900)

    p = subs.add_parser("settings", help="list or change settings")
    p.add_argument("--list", action="store_true")
    p.add_argument("--json", action="store_true")

    p = subs.add_parser("models", help="camera model library")
    p.add_argument("action", choices=("list", "show", "validate", "probe", "qualify", "export", "import"))
    p.add_argument("args", nargs="*")
    p.add_argument("--json", action="store_true")
    p.add_argument("--scope", choices=("record", "sync"))
    p.add_argument("--sync-device")

    p = subs.add_parser("doctor", help="check a camera SDK, FFmpeg or OS setup and print exact fix steps")
    p.add_argument("target", choices=("basler", "flir", "basler-gentl", "piopsin", "ffmpeg", "linux", "macos"))
    p.add_argument("--dry-run", action="store_true")

    p = subs.add_parser("flash", help="flash a sync device pack")
    p.add_argument("--pack", required=True)
    p.add_argument("--port", required=True)
    p.add_argument("--firmware")

    p = subs.add_parser("align", help="align a recording with a DAQ file")
    p.add_argument("recording")
    p.add_argument("--daq", required=True)
    p.add_argument("--channel", required=True)

    p = subs.add_parser("export-nwb", help="export a recording to NWB")
    p.add_argument("recording")
    p.add_argument("--timebase", default="host-utc")
    p.add_argument("--archive", action="store_true")
    p.add_argument("--out", required=True)

    p = subs.add_parser("setup-ffmpeg", help="download FFmpeg or choose an installed executable")
    p.add_argument("executable", nargs="?", type=Path)
    p.add_argument("--download", action="store_true", help="download FFmpeg to camrec user data")

    p = subs.add_parser("offload", help="copy recordings to another disk and verify them")
    p.add_argument("source")
    p.add_argument("dest")
    p.add_argument("--delete-source", action="store_true")
    return parser


def _resolve(spec: str) -> Callable[[argparse.Namespace], int] | None:
    module_name, func_name = spec.split(":")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name == module_name:
            return None
        raise
    return getattr(module, func_name)


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    argv, warning = translate_legacy(argv)
    if warning:
        print(warning, file=sys.stderr)
    args = build_parser().parse_args(argv)
    if args.command is None:
        return gui_main()
    from camrec.settings.runtime import apply_user_settings

    apply_user_settings()
    handler = _resolve(HANDLERS[args.command])
    if handler is None:
        print(f"camrec {args.command}: not implemented yet in camrec {__version__}.", file=sys.stderr)
        return EXIT_NOT_IMPLEMENTED
    return int(handler(args) or 0)


def gui_main() -> int:
    """Entry point of `camrec-gui` and of `camrec` without a subcommand."""
    if sys.stderr is not None and sys.stderr.isatty():
        print("=" * 64, file=sys.stderr)
        print("  CAMREC IS RUNNING", file=sys.stderr)
        print("  !! DO NOT CLOSE THIS TERMINAL WHILE THE APP IS OPEN !!", file=sys.stderr)
        print("  Closing it stops the recorder. Close camrec from its window", file=sys.stderr)
        print("  after recordings are verified.", file=sys.stderr)
        print("=" * 64, file=sys.stderr, flush=True)
    from camrec.settings.runtime import apply_user_settings

    apply_user_settings()
    handler = _resolve("camrec.ui.app:main")
    if handler is None:
        print(f"camrec: the GUI is not implemented yet in camrec {__version__}.", file=sys.stderr)
        return EXIT_NOT_IMPLEMENTED
    return int(handler() or 0)
