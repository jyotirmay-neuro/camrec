"""Set the local FFmpeg executable for future camrec launches."""

from camrec.tools.first_run import configure_ffmpeg, ffmpeg_plan


def run(args) -> int:
    path = args.executable or ffmpeg_plan().executable
    if path is None:
        print(ffmpeg_plan().instruction)
        return 2
    try:
        target = configure_ffmpeg(path)
    except (OSError, ValueError) as exc:
        print(f"FFmpeg setup failed: {exc}")
        return 2
    print(f"Using FFmpeg at {path}; saved in {target}")
    return 0
