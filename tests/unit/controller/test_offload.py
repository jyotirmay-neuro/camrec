"""Offload verifies the copied files before an explicit source deletion."""

import json

import pytest

from camrec.commands import offload as command


def _recording(tmp_path):
    source = tmp_path / "session"
    root = source / "mouse_camera"
    root.mkdir(parents=True)
    (root / "session.json").write_text('{"app_version":"0.1"}')
    (root / "joined.mkv").write_bytes(b"verified video bytes")
    return source


def test_verified_copy_and_explicit_deletion(tmp_path, monkeypatch):
    source = _recording(tmp_path)
    def check(root):
        assert root == tmp_path / "archive" / "session" / "mouse_camera"
        assert (root / "joined.mkv").read_bytes() == b"verified video bytes"
        return {"verdicts": {"COMPLETE": "pass", "TIMING": "pass", "SYNCED": "not_applicable"}}

    monkeypatch.setattr(command, "check_recording", check)
    target = command.offload(source, tmp_path / "archive", delete_source=True)
    assert not source.exists()
    manifest = json.loads((target / "offload_manifest.json").read_text())
    assert manifest["verified"] is True
    assert "mouse_camera/joined.mkv" in manifest["files"]


def test_failed_destination_check_keeps_source(tmp_path, monkeypatch):
    source = _recording(tmp_path)
    monkeypatch.setattr(command, "check_recording", lambda _root: {
        "verdicts": {"COMPLETE": "fail", "TIMING": "pass", "SYNCED": "not_applicable"}})
    with pytest.raises(ValueError, match="destination check failed"):
        command.offload(source, tmp_path / "archive", delete_source=True)
    assert (source / "mouse_camera" / "joined.mkv").exists()
    assert not (tmp_path / "archive" / "session" / "offload_manifest.json").exists()


def test_offload_rejects_live_recording_and_nested_target(tmp_path):
    source = _recording(tmp_path)
    with pytest.raises(ValueError, match="outside the source tree"):
        command.offload(source, source / "nested")
    from camrec.platform import acquire_instance_lock

    marker = source / "mouse_camera" / "raw_staging" / ".recording_active"
    marker.parent.mkdir()
    lock = acquire_instance_lock(marker)
    try:
        with pytest.raises(ValueError, match="still live"):
            command.offload(source, tmp_path / "archive")
    finally:
        lock.release()


def test_copied_summary_cannot_validate_video_in_original_folder(tmp_path, monkeypatch):
    from camrec.commands.check import check_recording

    source = _recording(tmp_path)
    original = source / "mouse_camera"
    copied = tmp_path / "copy"
    copied.mkdir()
    (copied / "session.json").write_text('{"app_version":"0.1"}')
    (copied / "recording_summary.json").write_text(json.dumps({
        "joined": {"verified": True, "path": str(original / "joined.mkv")},
        "frames": {"missing": 0}, "timing": {"cfr_ok": True}}))
    monkeypatch.setattr("camrec.commands.check._schema_errors", lambda _root: [])
    assert check_recording(copied)["verdicts"]["COMPLETE"] == "fail"
    (copied / "joined.mkv").write_bytes(b"verified video bytes")
    assert check_recording(copied)["verdicts"]["COMPLETE"] == "pass"
    (copied / "recording_summary.json").write_text(json.dumps({
        "joined": {"verified": True, "path": "C:\\old\\mouse_camera\\joined.mkv"},
        "frames": {"missing": 0}, "timing": {"cfr_ok": True}}))
    assert check_recording(copied)["verdicts"]["COMPLETE"] == "pass"
