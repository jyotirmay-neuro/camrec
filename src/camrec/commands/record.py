"""`camrec record --profile P --output DIR [--json]`: headless recording from a profile.

The profile is validated completely before anything is created or any camera is opened; an invalid profile
exits 2 with the offending key on stderr. Every camera of the profile records independently. The command
returns when every recording has finished (fixed durations), or after SIGINT/SIGTERM (free run: SIGINT is a
user stop, SIGTERM a shutdown); each recording is then joined and verified before it returns.

Exit codes: 0 every recording joined and verified; 1 a recording finished unverified (its data is kept for
`camrec recover`); 2 invalid profile; 4 a camera could not be opened (e.g. in use by another camrec).
"""

from __future__ import annotations

import json
import signal
import sys
import threading
from argparse import Namespace

from camrec.commands._common import headless_logging
from camrec.errors import CameraInUse, CamrecError, ProfileError
from camrec.settings.profiles import load_profile

EXIT_OK = 0
EXIT_UNVERIFIED = 1
EXIT_BAD_PROFILE = 2
EXIT_CAMERA = 4


def run(args: Namespace) -> int:
    try:
        profile = load_profile(args.profile)
    except FileNotFoundError:
        print(f"camrec record: profile not found: {args.profile}", file=sys.stderr)
        return EXIT_BAD_PROFILE
    except ProfileError as exc:
        print(f"camrec record: invalid profile: {exc}", file=sys.stderr)
        return EXIT_BAD_PROFILE
    if profile.groups:
        print("camrec record: [[group]] (synced recording) arrives with camera I/O and SyncLink "
              "(Phase 1 Tasks 12-13); record the cameras independently for now.", file=sys.stderr)
        return EXIT_BAD_PROFILE
    for i, cam in enumerate(profile.cameras):
        if cam.rotate_every != "off":
            print(f"camrec record: camera[{i}].rotate_every = {cam.rotate_every!r} arrives with multi-camera "
                  "(Phase 1 Task 10); recording one file.", file=sys.stderr)

    headless_logging(args)
    from camrec.controller import Controller  # after validation: nothing heavy for a bad profile

    s = profile.session
    ctl = Controller(output_dir=args.output)
    stop_reason = {"value": None}

    def on_signal(signum, _frame):
        reason = "shutdown" if signum == getattr(signal, "SIGTERM", None) else "user"
        stop_reason["value"] = reason
        for sess in ctl.sessions:
            sess.stop_all(reason)

    if threading.current_thread() is threading.main_thread():
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), on_signal)

    try:
        sess = ctl.open_session(vendor=s.vendor, codec=s.codec, encoder=s.encoder, chunk_minutes=s.chunk_minutes,
                                ram_buffer_bytes=s.ram_buffer_bytes)
        cams = []
        try:
            for i, c in enumerate(profile.cameras):
                cam = sess.add_camera(c.serial, c.subject_id)
                try:
                    cam.configure(duration=c.duration, clock=c.clock, **c.settings)
                except ProfileError as exc:
                    raise ProfileError(f"camera[{i}].{exc}") from None
                cams.append(cam)
        except ProfileError as exc:
            print(f"camrec record: invalid profile: {exc}", file=sys.stderr)
            return EXIT_BAD_PROFILE
        except CamrecError as exc:
            print(f"camrec record: {exc}", file=sys.stderr)
            return EXIT_CAMERA

        started = []
        for cam in cams:
            try:
                cam.start()
                started.append(cam)
            except CameraInUse as exc:
                print(f"camrec record: {exc}", file=sys.stderr)
                sess.stop_all("error")
                return EXIT_CAMERA
            except (CamrecError, OSError) as exc:
                print(f"camrec record: camera {cam.serial} could not start: {exc}", file=sys.stderr)
                sess.stop_all("error")
                return EXIT_CAMERA

        ok = True
        pending = list(started)
        while pending:
            for cam in list(pending):
                rec = cam.recording
                if not rec.done.wait(0.25):
                    continue
                pending.remove(cam)
                res = rec.result
                verified = bool(res and (res.summary.get("joined") or {}).get("verified"))
                ok = ok and verified
                if args.json and res is not None:
                    print(json.dumps({"path": str(res.path), "serial": cam.serial, "stop_reason": res.stop_reason,
                                      "verified": verified}), flush=True)
                elif res is not None:
                    print(f"{cam.serial}: {res.stop_reason}, {'verified' if verified else 'NOT verified'}: "
                          f"{res.path}", file=sys.stderr)
        return EXIT_OK if ok else EXIT_UNVERIFIED
    finally:
        ctl.close()
