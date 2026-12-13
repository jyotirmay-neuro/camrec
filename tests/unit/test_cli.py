"""Unit tests for the package skeleton: version, CLI parsing, legacy flags, paths, errors (Phase 1 Task 1)."""
import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

import camrec
from camrec import cli, errors, paths

REPO = Path(__file__).resolve().parents[2]


def test_version():
    assert camrec.__version__ == "0.1"


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == "camrec 0.1"


def test_python_dash_m():
    out = subprocess.run([sys.executable, "-m", "camrec", "--version"], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.strip() == "camrec 0.1"


def test_unknown_subcommand_exits_2():
    with pytest.raises(SystemExit) as exc:
        cli.main(["no-such-command"])
    assert exc.value.code == 2


@pytest.mark.parametrize("legacy,expected", [
    (["--self-check"], ["self-check"]),
    (["--recover", "D:/x"], ["recover", "D:/x"]),
    (["--recover", "D:/x", "--mixed", "cpu"], ["recover", "D:/x", "--mixed", "cpu"]),
    (["--timing-report", "D:/x"], ["timing-report", "D:/x"]),
    (["--bench", "c.mkv", "--frames", "900"], ["bench", "c.mkv", "--frames", "900"]),
    (["--log-dir", "L", "--self-check"], ["--log-dir", "L", "self-check"]),
])
def test_legacy_flags_translate(legacy, expected):
    new, warning = cli.translate_legacy(legacy)
    assert new == expected
    assert "deprecated" in warning.lower()


@pytest.mark.parametrize("argv", [["self-check"], ["record", "--profile", "p.toml"], ["--version"], []])
def test_modern_argv_untouched(argv):
    assert cli.translate_legacy(argv) == (argv, "")


def test_legacy_flag_prints_deprecation(capsys):
    code = cli.main(["--timing-report", str(REPO / "does-not-exist")])
    assert "deprecated" in capsys.readouterr().err.lower()
    assert isinstance(code, int)


def test_every_contract_subcommand_is_registered():
    parser = cli.build_parser()
    names = set(parser._subparsers._group_actions[0].choices)  # noqa: SLF001 (argparse has no public API)
    assert {"self-check", "record", "recover", "check", "timing-report", "bench", "settings", "models",
            "doctor", "flash", "align", "export-nwb", "offload"} <= names


def test_unimplemented_subcommand_says_so(capsys, monkeypatch):
    monkeypatch.setitem(cli.HANDLERS, "align", "camrec.commands.missing:run")
    code = cli.main(["align", "a", "--daq", "b", "--channel", "c"])
    assert code == cli.EXIT_NOT_IMPLEMENTED
    assert "not implemented" in capsys.readouterr().err.lower()


# ---------------------------------------------------------------- paths

def test_config_dir_override(monkeypatch, tmp_path):
    monkeypatch.delenv("CAMREC_PORTABLE", raising=False)
    monkeypatch.setenv("CAMREC_CONFIG_DIR", str(tmp_path / "cfg"))
    assert paths.settings_file() == tmp_path / "cfg" / "settings.json"


def test_portable_root(monkeypatch, tmp_path):
    monkeypatch.delenv("CAMREC_CONFIG_DIR", raising=False)
    monkeypatch.setenv("CAMREC_PORTABLE", str(tmp_path))
    assert paths.settings_file() == tmp_path / "settings" / "settings.json"
    assert paths.log_dir() == tmp_path / "logs"


def test_default_dirs_are_outside_the_package(monkeypatch):
    monkeypatch.delenv("CAMREC_PORTABLE", raising=False)
    monkeypatch.delenv("CAMREC_CONFIG_DIR", raising=False)
    pkg = Path(camrec.__file__).resolve().parent
    for p in (paths.settings_file(), paths.log_dir(), paths.data_dir()):
        assert pkg not in p.resolve().parents, p
        assert "camrec" in str(p).lower()


def test_portable_marker_next_to_runtime(monkeypatch, tmp_path):
    monkeypatch.delenv("CAMREC_PORTABLE", raising=False)
    monkeypatch.delenv("CAMREC_CONFIG_DIR", raising=False)
    (tmp_path / "runtime").mkdir()
    (tmp_path / "portable.txt").write_text("portable install\n")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "runtime" / "python.exe"))
    assert paths.portable_root() == tmp_path


# ---------------------------------------------------------------- errors

def test_error_hierarchy():
    for name in ("VendorMismatch", "SubjectRequired", "DurationTooLong", "ExcludedCamera", "ProfileError",
                 "RefusedByPreflight"):
        assert issubclass(getattr(errors, name), errors.CamrecError)


def test_refused_by_preflight_carries_verdicts():
    exc = errors.RefusedByPreflight("no space", verdicts=["v"])
    assert exc.verdicts == ["v"] and "no space" in str(exc)


# ---------------------------------------------------------------- v5.4 kept verbatim

def test_v54_copy_is_byte_identical_to_baseline():
    # Pin the original v5.4 byte hash directly so the compatibility check survives
    # public-repository history maintenance without changing the baseline.
    baseline_sha256 = "67789e40b9530530f403912ecb032827b3ffe58799274fab7e90abf9a9bc18e0"
    copy = (REPO / "src" / "camrec" / "testing" / "legacy" / "v54.py").read_bytes()
    assert hashlib.sha256(copy).hexdigest() == baseline_sha256


def test_importing_camrec_testing_does_not_import_v54():
    code = "import sys, camrec.testing.legacy; print('camrec.testing.legacy.v54' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
