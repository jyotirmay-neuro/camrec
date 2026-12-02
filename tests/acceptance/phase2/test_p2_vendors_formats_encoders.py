"""Phase 2 / More vendors (genicam, PySpin doctor), pixel formats, encoders (plan §3.2, §5.3, §9.4)."""
import os

import pytest

from helpers import metadata_rows

pytestmark = pytest.mark.phase2


# ---------------------------------------------------------------- vendors

def test_flir_descriptors_and_dialects_ship(models):
    ids = models.builtin_ids()
    assert "flir/BFS-U3-16S2M" in ids
    for dialect in ("flir/_dialect/sfnc2-usb", "flir/_dialect/pgr-legacy"):
        assert models.load(dialect).abstract is True


def test_flir_session_with_mixed_flir_models_on_fake_driver(controller, testing, make_rig):
    cams = [testing.FakeCameraSpec(serial="F1", vendor="flir", model="BFS-U3-16S2M", width=64, height=48,
                                   fps=30.0, pixel_format="Mono8", tick_hz=1e9),
            testing.FakeCameraSpec(serial="F2", vendor="flir", model="BFS-U3-04S2M", width=64, height=48,
                                   fps=60.0, pixel_format="Mono8", tick_hz=1e9)]
    rig = make_rig(cameras=cams)
    sess = controller(rig).open_session(vendor="flir")
    handles = [sess.add_camera(s, subject_id=f"m{i}") for i, s in enumerate(("F1", "F2"))]
    for h in handles:
        h.configure(duration="00:00:02", codec="FFV1")
        h.start()
    for h in handles:
        s = h.wait_finished(timeout=300).summary
        assert s["camera"]["vendor"] == "flir" and s["joined"]["verified"]
        assert "counter_value_chunk" in s["audits"]["not_run"], "BFS has no counter chunk: say so"


def test_doctor_flir_reports_missing_sdk(cli):
    proc = cli("doctor", "flir")
    out = (proc.stdout + proc.stderr).lower()
    assert "spinnaker" in out and ("python 3.10" in out or "python 3.12" in out)


def test_pylon_never_routes_non_basler_cameras(camrec):
    gen = __import__("camrec.drivers.genicam", fromlist=["x"])
    assert gen.allowed_producer("Basler", camera_vendor="flir") is False
    assert gen.allowed_producer("Teledyne FLIR", camera_vendor="flir") is True


@pytest.mark.needs_gentl
def test_genicam_driver_records_real_camera(controller, tmp_path):
    from camrec.controller import Controller
    serial = os.environ["CAMREC_TEST_GENTL_SERIAL"]
    ctl = Controller(output_dir=tmp_path, env={"CAMREC_GENTL_CTI": os.environ["CAMREC_TEST_GENTL_CTI"]})
    vendor = os.environ.get("CAMREC_TEST_GENTL_VENDOR", "basler")
    cam = ctl.open_session(vendor=vendor, route="gentl").add_camera(serial, subject_id="m1")
    cam.configure(duration="00:00:05", codec="FFV1")
    cam.start()
    assert cam.wait_finished(timeout=300).summary["joined"]["verified"]
    ctl.close()


# ---------------------------------------------------------------- pixel formats

@pytest.mark.parametrize("fmt,bits,codec", [
    ("Mono10", 10, "FFV1"), ("Mono12", 12, "FFV1"), ("Mono16", 16, "FFV1"),
    ("Mono12p", 12, "FFV1"), ("Mono12Packed", 12, "FFV1"),
    ("BayerRG8", 8, "FFV1"), ("RGB8", 8, "FFV1"),
    ("Mono12", 12, "H265"), ("BayerRG8", 8, "H264"),
])
def test_pixel_format_roundtrip(controller, testing, make_rig, fmt, bits, codec):
    spec = testing.FakeCameraSpec(serial="FAKE0001", vendor="basler", model="a2A2048-114umBAS", width=64,
                                  height=48, fps=30.0, pixel_format=fmt, tick_hz=1e9)
    rig = make_rig(cameras=[spec])
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration="00:00:02", codec=codec, pixel_format=fmt)
    cam.start()
    res = cam.wait_finished(timeout=300)
    s = res.summary
    assert s["joined"]["verified"] is True
    assert s["pixel"]["pfnc"] == fmt and s["pixel"]["significant_bits"] == bits
    rows = metadata_rows(res.path)
    if codec == "FFV1" and not fmt.startswith(("Bayer",)):
        assert all(r["decoded_md5"] == r["raw_md5"] for r in rows), "FFV1 must be bit-exact"
    else:
        assert s["verification"]["psnr_peak"] == 2 ** bits - 1


def test_mono12p_and_mono12packed_unpack_differently(camrec):
    px = __import__("camrec.core.pixels", fromlist=["x"])
    import numpy as np
    vals = np.array([[0x123, 0xABC]], dtype=np.uint16)
    p = px.pack(vals, "Mono12p")
    q = px.pack(vals, "Mono12Packed")
    assert p != q
    assert (px.unpack(p, "Mono12p", 2, 1) == vals).all()
    assert (px.unpack(q, "Mono12Packed", 2, 1) == vals).all()


# ---------------------------------------------------------------- encoders

def test_ffmpeg_version_is_part_of_the_join_key(controller, make_rig, testing):
    rig = make_rig(1, faults={"FAKE0001": testing.FaultPlan(ffmpeg_version_change_on_chunk=1)})
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration="00:00:04", codec="H264", chunk_seconds=1)
    cam.start()
    s = cam.wait_finished(timeout=300).summary
    assert s["joined"]["mixed_encoders"] is True or s["joined"]["verified"] is False, \
        "chunks from different ffmpeg builds may never be joined silently"


def test_pinned_ffmpeg_is_9(camrec):
    enc = __import__("camrec.core.ffmpeg", fromlist=["x"])
    info = enc.detect()
    assert info.version_tuple[0] >= 9


@pytest.mark.needs_gpu_encoder
@pytest.mark.parametrize("encoder", ["hevc_vaapi", "hevc_videotoolbox"])
def test_hw_encoder_passes_probe_gate(camrec, encoder):
    enc = __import__("camrec.core.encoders", fromlist=["x"])
    probe = enc.probe(encoder)
    if probe.state == "absent":
        pytest.skip(f"{encoder} not available here")
    assert probe.state == "verified", probe.reason


def test_vaapi_and_videotoolbox_are_registered(camrec):
    enc = __import__("camrec.core.encoders", fromlist=["x"])
    names = set(enc.registered())
    assert {"hevc_vaapi", "h264_vaapi", "hevc_videotoolbox", "h264_videotoolbox"} <= names
