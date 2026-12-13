"""GPU claims must be backed by an accessible device."""

from camrec.core import encoders


def test_vaapi_without_render_device_is_absent(monkeypatch):
    monkeypatch.setattr(encoders.sys, "platform", "linux")
    monkeypatch.setattr(encoders, "_vaapi_render_device_available", lambda: False)
    result = encoders.probe("hevc_vaapi")
    assert result.state == "absent"
    assert "render device" in result.reason
