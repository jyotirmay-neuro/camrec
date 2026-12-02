"""Phase 1 / Crash recovery, recording lock, shutdown accounting (plan §7.4, §7.5, §9.3)."""
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from helpers import recordings_in, run_cli, summary, write_profile

pytestmark = pytest.mark.phase1


def profile(tmp_path, serials, duration='"free"'):
    cams = "\n".join(f'[[camera]]\nserial = "{s}"\nsubject_id = "m{i}"\nduration = {duration}\n'
                     for i, s in enumerate(serials, 1))
    return write_profile(tmp_path / "p.toml",
                         f'schema_version = 1\n[session]\nvendor = "basler"\ncodec = "FFV1"\n{cams}')


def start_headless(rig, prof, out):
    env = dict(os.environ, **rig.env)
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" else {}
    return subprocess.Popen([sys.executable, "-m", "camrec", "record", "--profile", str(prof),
                             "--output", str(out)], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, **kw)


def wait_for(predicate, timeout=120, proc=None):
    """Poll predicate; if the recorder process `proc` has already exited, stop at once and fail with its
    output (a dead recorder can never satisfy the predicate)."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if predicate():
            return True
        if proc is not None and proc.poll() is not None:
            out, err = proc.communicate()
            raise AssertionError(f"recorder exited with {proc.returncode} before the condition held:\n{out}\n{err}")
        time.sleep(0.25)
    return False


def raw_chunks(out):
    return list(out.rglob("raw_staging/chunk_*.raw"))


@pytest.mark.parametrize("n_cams", [1, 3])
def test_power_cut_then_recover_finds_everything(make_rig, tmp_path, n_cams):
    rig = make_rig(n_cams, clock="real")
    out = tmp_path / "out"
    serials = [f"FAKE{i:04d}" for i in range(1, n_cams + 1)]
    proc = start_headless(rig, profile(tmp_path, serials), out)
    assert wait_for(lambda: len(raw_chunks(out)) >= n_cams, proc=proc), "recording never started"
    time.sleep(2)
    proc.kill()                                  # power cut: no clean stop
    proc.wait(30)
    rec = run_cli("recover", out, "--mixed", "cpu", env=rig.env, timeout=900)
    assert rec.returncode == 0, rec.stderr
    recs = recordings_in(out)
    assert len(recs) == n_cams, "recover must walk session folders recursively"
    for r in recs:
        s = summary(r)
        assert s["joined"]["verified"] is True
        assert not (r / "raw_staging").exists()


def test_recover_never_touches_a_live_recording(make_rig, tmp_path):
    rig = make_rig(1, clock="real")
    out = tmp_path / "out"
    proc = start_headless(rig, profile(tmp_path, ["FAKE0001"]), out)
    try:
        assert wait_for(lambda: raw_chunks(out), proc=proc)
        before = {p: p.stat().st_size for p in out.rglob("*") if p.is_file()}
        marker = next(out.rglob(".recording_active"))
        rec = run_cli("recover", out, env=rig.env, timeout=120)
        assert rec.returncode == 0
        assert marker.exists(), "recover removed the live recording's lock marker"
        assert not recordings_in(out), "recover joined a live recording"
        for p in before:
            assert p.exists(), f"recover deleted {p}"
    finally:
        proc.kill()
        proc.wait(30)


def test_v54_crash_folder_is_recovered(testing, make_rig, tmp_path):
    rig = make_rig(1, faults={"FAKE0001": testing.FaultPlan(crash_after_frames=200)})
    crashed = testing.legacy.run_v54(rig, seconds=30, output_dir=tmp_path / "v54", codec="FFV1")
    assert list(crashed.rglob("raw_staging/chunk_*.raw"))
    rec = run_cli("recover", tmp_path / "v54", env=rig.env, timeout=600)
    assert rec.returncode == 0, rec.stderr
    assert list(crashed.glob("*.mkv")), "v5.4 crash folder was not joined"


@pytest.mark.posix_only
def test_sigterm_counts_tail_loss_and_stops_cleanly(make_rig, tmp_path):
    rig = make_rig(1, clock="real")
    out = tmp_path / "out"
    proc = start_headless(rig, profile(tmp_path, ["FAKE0001"]), out)
    assert wait_for(lambda: raw_chunks(out), proc=proc)
    time.sleep(2)
    proc.send_signal(signal.SIGTERM)
    proc.wait(120)
    run_cli("recover", out, env=rig.env, timeout=600)
    (rec,) = recordings_in(out)
    s = summary(rec)
    assert s["stop_reason"] == "shutdown"
    assert "shutdown" in s["frames"]["lost_by_cause"]          # counted, possibly 0, never silent
    events = [json.loads(line) for line in (rec / "events.jsonl").read_text().splitlines()]
    assert any(e["attributes"]["event"] == "stop_requested" for e in events)


def test_second_headless_instance_cannot_steal_a_camera(make_rig, tmp_path):
    rig = make_rig(1, clock="real")
    out = tmp_path / "out"
    first = start_headless(rig, profile(tmp_path, ["FAKE0001"]), out)
    try:
        assert wait_for(lambda: raw_chunks(out), proc=first)
        second = run_cli("record", "--profile", profile(tmp_path, ["FAKE0001"]), "--output",
                         tmp_path / "out2", env=rig.env, timeout=60)
        assert second.returncode != 0
        assert "in use" in (second.stderr + second.stdout).lower()
    finally:
        first.kill()
        first.wait(30)
