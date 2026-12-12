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
    grouped = {serial for group in profile.groups for serial in group.cameras}
    by_serial = {camera.serial: camera for camera in profile.cameras}
    for i, group in enumerate(profile.groups):
        if any(by_serial[serial].rotate_every != "off" for serial in group.cameras):
            print(f"camrec record: group[{i}].cameras: rotation of sync-device members is unavailable",
                  file=sys.stderr)
            return EXIT_BAD_PROFILE
        if group.clock != "sync-device":
            print(f"camrec record: group[{i}].clock: external groups need a shared pulse index",
                  file=sys.stderr)
            return EXIT_BAD_PROFILE
        durations = {by_serial[serial].duration for serial in group.cameras}
        if group.duration is None and (len(durations) != 1 or None in durations):
            print(f"camrec record: group[{i}].duration: set a fixed group duration when member durations differ",
                  file=sys.stderr)
            return EXIT_BAD_PROFILE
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
        sess = ctl.open_session(vendor=s.vendor, route=s.route or None, codec=s.codec, encoder=s.encoder,
                                chunk_minutes=s.chunk_minutes,
                                ram_buffer_bytes=s.ram_buffer_bytes)
        cams = []
        try:
            for i, c in enumerate(profile.cameras):
                cam = sess.add_camera(c.serial, c.subject_id)
                try:
                    cam.configure(duration=c.duration, clock=c.clock, roles=c.roles,
                                  rotate_every=c.rotate_every, **c.settings)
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
        groups = []
        for i, config in enumerate(profile.groups):
            try:
                group = sess.create_group(config.cameras, clock=config.clock, sync_device=config.sync_device,
                                          rate_hz=config.rate_hz)
                duration = config.duration or by_serial[config.cameras[0]].duration
                group.start(duration=duration)
                groups.append(group)
            except (CamrecError, OSError) as exc:
                print(f"camrec record: group[{i}] could not start: {exc}", file=sys.stderr)
                sess.stop_all("error")
                return EXIT_CAMERA
        for cam in (cam for cam in cams if cam.serial not in grouped):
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
        for group in groups:
            try:
                results = group.wait_finished(timeout=None)
            except (CamrecError, OSError, TimeoutError) as exc:
                print(f"camrec record: group did not finish: {exc}", file=sys.stderr)
                sess.stop_all("error")
                return EXIT_UNVERIFIED
            for cam, res in zip(group.cameras, results, strict=True):
                verified = bool(res and (res.summary.get("joined") or {}).get("verified"))
                ok = ok and verified and res.stop_reason != "error"
                if args.json:
                    print(json.dumps({"path": str(res.path), "serial": cam.serial, "stop_reason": res.stop_reason,
                                      "verified": verified}), flush=True)
                else:
                    print(f"{cam.serial}: {res.stop_reason}, {'verified' if verified else 'NOT verified'}: "
                          f"{res.path}", file=sys.stderr)
        pending = list(started)
        while pending:
            for cam in list(pending):
                rec = cam.recording
                if not rec.done.wait(0.25):
                    continue
                pending.remove(cam)
                for res in rec.results:
                    verified = bool((res.summary.get("joined") or {}).get("verified"))
                    ok = ok and verified and res.stop_reason != "error"
                    if args.json:
                        print(json.dumps({"path": str(res.path), "serial": cam.serial,
                                          "stop_reason": res.stop_reason, "verified": verified}), flush=True)
                    else:
                        print(f"{cam.serial}: {res.stop_reason}, {'verified' if verified else 'NOT verified'}: "
                              f"{res.path}", file=sys.stderr)
        return EXIT_OK if ok else EXIT_UNVERIFIED
    finally:
        ctl.close()
