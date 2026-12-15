"""Fix instructions name this installation's own Python and quote shell-special package specs."""

from pathlib import Path

from camrec import install_help


def test_pip_command_quotes_version_specifiers_and_uses_this_python(monkeypatch):
    monkeypatch.setattr(install_help, "embedded_runtime", lambda: False)
    monkeypatch.setattr(install_help, "needs_admin", lambda: False)
    command = install_help.pip_install_command(install_help.FLIR_PACKAGES)
    assert str(install_help.python_exe()) in command
    assert '"harvesters>=1.4,<2"' in command
    assert "--target" not in command


def test_embedded_runtime_installs_into_its_site_packages(monkeypatch, tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "python312._pth").write_text("python312.zip\n")
    monkeypatch.setattr(install_help, "python_exe", lambda: runtime / "python.exe")
    monkeypatch.setattr(install_help, "needs_admin", lambda: False)
    args = install_help.pip_install_args(install_help.BASLER_PACKAGES)
    assert args[args.index("--target") + 1] == str(runtime / "Lib" / "site-packages")


def test_admin_owned_runtime_is_not_installed_silently(monkeypatch):
    monkeypatch.setattr(install_help, "needs_admin", lambda: True)
    ok, text = install_help.install_packages(install_help.BASLER_PACKAGES)
    assert not ok and "sudo" in text


def test_ffmpeg_fix_gives_runnable_commands():
    text = install_help.ffmpeg_fix().text()
    assert "-m camrec setup-ffmpeg --download" in text
    assert "Check & fix" in text


def test_gentl_producer_choice_is_remembered(monkeypatch, tmp_path):
    monkeypatch.setenv("CAMREC_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.delenv("CAMREC_GENTL_CTI", raising=False)
    cti = tmp_path / "Spinnaker_GenTL.cti"
    cti.write_bytes(b"x")
    install_help.save_gentl_cti(cti)
    monkeypatch.delenv("CAMREC_GENTL_CTI")
    install_help.apply_gentl_cti()
    import os
    assert Path(os.environ["CAMREC_GENTL_CTI"]) == cti.resolve()


def test_default_output_folder_is_documents_camrec(monkeypatch, tmp_path):
    from camrec.controller import controller

    monkeypatch.setenv("CAMREC_CONFIG_DIR", str(tmp_path / "cfg"))
    assert controller.default_output_dir().name == "Camrec"
    assert controller.default_output_dir().parent.name.lower() in ("documents", "my documents")
    assert controller.saved_output_dir() == controller.default_output_dir()
    controller.remember_output_dir(tmp_path / "videos")
    assert controller.saved_output_dir() == tmp_path / "videos"
