"""Offload verifies the copied files before an explicit source deletion."""

import json

import pytest

from camrec.tools import offload as service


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
        assert root in (source / "mouse_camera", tmp_path / "archive" / "session" / "mouse_camera")
        assert (root / "joined.mkv").read_bytes() == b"verified video bytes"
        return {"verdicts": {"COMPLETE": "pass", "TIMING": "pass", "SYNCED": "not_applicable"}}

    monkeypatch.setattr(service, "check_recording", check)
    target = service.offload(source, tmp_path / "archive", delete_source=True)
    assert not (source / "mouse_camera").exists()
    manifest = (target / "offload_manifest.sha256").read_text()
    assert "mouse_camera/joined.mkv" in manifest


def test_failed_destination_check_keeps_source(tmp_path, monkeypatch):
    source = _recording(tmp_path)
    def check(root):
        return {"verdicts": {"COMPLETE": "pass" if root == source / "mouse_camera" else "fail",
                             "TIMING": "pass", "SYNCED": "not_applicable"},
                "problems": ["copied video failed"] if root != source / "mouse_camera" else []}
    monkeypatch.setattr(service, "check_recording", check)
    with pytest.raises(ValueError, match="copied recording did not pass checks"):
        service.offload(source, tmp_path / "archive", delete_source=True)
    assert (source / "mouse_camera" / "joined.mkv").exists()
    assert not (tmp_path / "archive" / "session" / "offload_manifest.sha256").exists()


def test_offload_rejects_live_recording_and_nested_target(tmp_path):
    source = _recording(tmp_path)
    with pytest.raises(ValueError, match="must be separate"):
        service.offload(source, source / "nested")
    from camrec.platform import acquire_instance_lock

    marker = source / "mouse_camera" / "raw_staging" / ".recording_active"
    marker.parent.mkdir()
    lock = acquire_instance_lock(marker)
    try:
        with pytest.raises(ValueError, match="recording in progress"):
            service.offload(source, tmp_path / "archive")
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
