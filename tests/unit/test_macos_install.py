"""A Mac source install receives actionable diagnostics when its ffmpeg cannot execute."""

from argparse import Namespace

from camrec.commands import doctor, self_check


def test_doctor_macos_describes_source_install_and_shutdown_limit(capsys):
    assert doctor.run(Namespace(target="macos", dry_run=True)) == 0
    out = capsys.readouterr().out
    assert "git clone" in out and "pip install" in out and "self-check" in out
    assert "cannot hold shutdown" in out and "IMAGEIO_FFMPEG_EXE" in out


def test_macos_ffmpeg_sigkill_gets_actionable_diagnostic():
    detail = self_check._ffmpeg_failure(-9, "", "/tmp/ffmpeg", platform="darwin")
    assert "SIGKILL" in detail and "doctor macos" in detail and "IMAGEIO_FFMPEG_EXE" in detail
    other = self_check._ffmpeg_failure(-9, "", "/tmp/ffmpeg", platform="linux")
    assert "signature" not in other


def test_self_check_reports_ffmpeg_spawn_failure(monkeypatch):
    def fail(*_args, **_kwargs):
        raise PermissionError("blocked")

    monkeypatch.setattr(self_check.subprocess, "run", fail)
    okay, detail = self_check._ffmpeg_roundtrip("/tmp/ffmpeg")
    assert not okay and "blocked" in detail
