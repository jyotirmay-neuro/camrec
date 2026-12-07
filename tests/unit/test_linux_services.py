"""Logind status must report the ability to acquire a lock, not just list one."""

from subprocess import CompletedProcess

from camrec.platform import linux


def test_logind_status_probes_acquisition(monkeypatch):
    seen = []
    monkeypatch.setattr(linux.shutil, "which", lambda _name: "/usr/bin/systemd-inhibit")

    def run(argv, **_kwargs):
        seen.append(argv)
        return CompletedProcess(argv, 1)

    monkeypatch.setattr(linux.subprocess, "run", run)
    assert not linux.logind_available()
    assert linux.statuses()["keep_awake"].state == "unavailable"
    assert all("--what=sleep:idle" in argv and "--mode=block" in argv for argv in seen)

    monkeypatch.setattr(linux.subprocess, "run", lambda argv, **_kw: CompletedProcess(argv, 0))
    assert linux.statuses()["keep_awake"].state == "ok"
