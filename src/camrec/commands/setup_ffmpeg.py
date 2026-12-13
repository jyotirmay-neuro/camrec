"""Set the local FFmpeg executable for future camrec launches."""

import subprocess
import zipfile

from camrec.tools.first_run import configure_ffmpeg, download_ffmpeg, ffmpeg_plan


def run(args) -> int:
    try:
        if args.download and args.executable:
            raise ValueError("Choose --download or an existing executable path")
        path = download_ffmpeg() if args.download else args.executable or ffmpeg_plan().executable
        if path is None:
            print(ffmpeg_plan().instruction)
            return 2
        target = configure_ffmpeg(path)
    except (OSError, ValueError, subprocess.TimeoutExpired, zipfile.BadZipFile) as exc:
        print(f"FFmpeg setup failed: {exc}")
        return 2
    print(f"Using FFmpeg at {path}; saved in {target}")
    return 0
