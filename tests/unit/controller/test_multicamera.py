"""Unit tests for the multi-camera invariants (Phase 1 Task 10, plan §7.2): parked GPU-failure jobs never
block other cameras, the decision's timeout default, and cumulative RAM-pool locking."""

from __future__ import annotations

import sys
import time

import numpy as np
import pytest

from camrec.controller import Controller
from camrec.controller.decisions import Decision, PendingAnswer
from camrec.core.ram_budget import RamBudget
from camrec.testing import FakeCameraSpec, FakeRig, FaultPlan


def a2a(serial, **kw):
    base = dict(vendor="basler", model="a2A2048-114umBAS", width=32, height=24, fps=30.0, pixel_format="Mono8",
                tick_hz=1e9)
    base.update(kw)
    return FakeCameraSpec(serial=serial, **base)


def test_pending_answer_takes_the_default_after_the_timeout():
    d = Decision(kind="mixed_encoders", text="?", choices=("cpu", "gpu", "keep"), default="cpu")
    p = PendingAnswer(d, timeout_s=0.2)
    assert p.poll() is None
    time.sleep(0.3)
    ans, who = p.poll()
    assert ans == "cpu" and "default" in who
    d2 = Decision(kind="mixed_encoders", text="?", choices=("cpu", "gpu", "keep"), default="cpu")
    d2.answer("keep", who="user")
    assert PendingAnswer(d2, 60).poll() == ("keep", "user")


def test_unanswered_gpu_question_does_not_block_other_cameras(tmp_path):
    rig = FakeRig(cameras=[a2a("FAKE0001"), a2a("FAKE0002")], fake_gpu=True,
                  faults={"FAKE0001": FaultPlan(gpu_fail_on_chunk=0)}, workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env, mixed_ask_timeout_s=600)
    try:
        sess = ctl.open_session(vendor="basler")
        gpu = sess.add_camera("FAKE0001", subject_id="m1")
        gpu.configure(duration="00:00:02", codec="H264", encoder="fakegpu")
        gpu.start()
        deadline = time.monotonic() + 120
        while not sess.decisions and time.monotonic() < deadline:
            time.sleep(0.2)
        assert len(sess.decisions) == 1 and not sess.decisions[0].answered
        cpu = sess.add_camera("FAKE0002", subject_id="m2")
        cpu.configure(duration="00:00:02", codec="FFV1")
        cpu.start()
        other = cpu.wait_finished(timeout=120)          # finishes while the question is still open
        assert other.summary["joined"]["verified"] is True
        assert not sess.decisions[0].answered and gpu.state == "encoding"
        sess.decisions[0].answer("cpu")
        res = gpu.wait_finished(timeout=120)
        assert res.summary["joined"]["verified"] is True and res.summary["joined"]["mixed_encoders"] is True
        assert res.summary["encoder"]["name"] == "fakegpu", "the binding is reported as bound, never substituted"
    finally:
        ctl.close()


def test_fake_gpu_needs_a_fake_rig_with_it(tmp_path):
    rig = FakeRig(cameras=[a2a("FAKE0001")], workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        cam = ctl.open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
        cam.configure(duration="00:00:01", codec="H264", encoder="fakegpu")
        with pytest.raises(Exception, match="fake_gpu"):
            cam.start()
    finally:
        ctl.close()


@pytest.mark.skipif(sys.platform != "win32", reason="pool locking is Windows-only")
def test_ram_budget_locks_pools_cumulatively():
    budget = RamBudget()
    pools = [[np.zeros((64, 1024, 1024), np.uint8)] for _ in range(3)]      # 3 x 64 MiB
    locked = [budget.lock(f"p{i}", p) for i, p in enumerate(pools)]
    assert locked == [64 << 20] * 3, "every pool fully locked, not only the last one"
    assert budget.total() == 3 * (64 << 20)
    budget.release("p1")
    assert budget.total() == 2 * (64 << 20)
    budget.release("p1")                    # releasing twice is harmless
    for k in ("p0", "p2"):
        budget.release(k)
    assert budget.total() == 0
