"""Phase 2 / Barcodes, align + importers, check SYNCED, NWB export, offload, schedules, alerts
(plan §6.9, §7.6, §11)."""
import http.server
import json
import os
import threading
from pathlib import Path

import pytest

from helpers import check_json, recordings_in

pytestmark = pytest.mark.phase2


# ---------------------------------------------------------------- barcodes

@pytest.mark.parametrize("fmt", ["allen-openephys-v1", "rsync", "long-bar"])
def test_barcode_encode_decode_roundtrip(camrec, fmt):
    bc = __import__("camrec.sync.barcodes", fromlist=["x"])
    enc = bc.encoder(fmt, seed=3)
    edges = enc.edges(duration_s=120.0)                       # list of (t_s, level)
    found = bc.decode(fmt, edges)
    assert len(found) >= 8
    assert [b.value for b in found] == [enc.value_at(b.t_s) for b in found]


def test_oversized_barcode_refused_not_zero_filled(camrec):
    bc = __import__("camrec.sync.barcodes", fromlist=["x"])
    with pytest.raises(ValueError):
        bc.decode("allen-openephys-v1", [(0.0, 1), (5.0, 0)])   # a 5 s bar exceeds the decoder window


# ---------------------------------------------------------------- align

def synced_recording(controller, testing, make_rig, seconds=60):
    rig = make_rig(1)
    dev = testing.SimulatedSyncDevice(board="rp2040", rig=rig)
    sess = controller(rig).open_session(vendor="basler")
    sess.add_camera("FAKE0001", subject_id="m1")
    dev.wire("FAKE0001", trigger_line="Line2", exposure_line="Line3")
    grp = sess.create_group(["FAKE0001"], clock="sync-device", sync_device=dev.url, rate_hz=30.0,
                            barcode={"format": "allen-openephys-v1", "output": 5})
    grp.start(duration=f"00:{seconds // 60:02d}:{seconds % 60:02d}")
    (r,) = grp.wait_finished(timeout=900)
    return rig, dev, r


@pytest.mark.parametrize("fmt", ["csv", "npy"])
def test_align_simulated_daq_within_one_frame(controller, testing, make_rig, tmp_path, cli, fmt):
    rig, dev, r = synced_recording(controller, testing, make_rig)
    daq = testing.simulated_daq_file(dev, tmp_path / f"daq.{fmt}", rate_hz=30000, offset_s=12.345,
                                     drift_ppm=35.0, channels={"barcode": 5, "exposure": "FAKE0001"})
    proc = cli("align", r.path, "--daq", daq, "--channel", "barcode", env=rig.env)
    assert proc.returncode == 0, proc.stderr
    a = json.loads((r.path / "alignment.json").read_text())
    assert a["residual_max_s"] < 1 / 30.0
    assert abs(a["fit"]["offset_s"] - 12.345) < 1e-3
    assert abs(a["fit"]["drift_ppm"] - 35.0) < 1.0


@pytest.mark.needs_samples
@pytest.mark.parametrize("importer,pattern", [("openephys", "openephys/**/structure.oebin"),
                                              ("spikeglx", "spikeglx/*.nidq.meta"),
                                              ("intan", "intan/*.rhd"),
                                              ("tdms", "tdms/*.tdms")])
def test_importers_read_lab_samples(camrec, importer, pattern):
    imp = __import__(f"camrec.align.importers.{importer}", fromlist=["x"])
    files = list((__import__("pathlib").Path(os.environ["CAMREC_TEST_SAMPLES"])).glob(pattern))
    if not files:
        pytest.skip(f"no {importer} sample")
    sig = imp.read_digital(files[0])
    assert sig.channels and sig.sample_rate_hz > 0


def test_check_synced_verdict(controller, testing, make_rig):
    rig = make_rig(2)
    dev = testing.SimulatedSyncDevice(board="rp2040", rig=rig)
    sess = controller(rig).open_session(vendor="basler")
    for i in (1, 2):
        sess.add_camera(f"FAKE000{i}", subject_id=f"m{i}")
        dev.wire(f"FAKE000{i}", trigger_line="Line2", exposure_line="Line3")
    grp = sess.create_group(["FAKE0001", "FAKE0002"], clock="sync-device", sync_device=dev.url, rate_hz=30.0)
    grp.start(duration="00:00:05")
    results = grp.wait_finished(timeout=300)
    code, data = check_json(results[0].path.parent, env=rig.env)
    assert code == 0
    assert all(r["verdicts"]["SYNCED"] == "pass" for r in data["recordings"])


# ---------------------------------------------------------------- NWB

@pytest.mark.parametrize("codec,clean", [("H264", True), ("FFV1", True), ("H265", False)])
def test_export_nwb_and_inspector(controller, make_rig, tmp_path, cli, codec, clean):
    rig = make_rig(1)
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration="00:00:03", codec=codec)
    cam.start()
    r = cam.wait_finished(timeout=300)
    proc = cli("export-nwb", r.path, "--timebase", "host-utc", "--out", tmp_path / "x.nwb", env=rig.env)
    assert proc.returncode == 0, proc.stderr
    from nwbinspector import inspect_nwbfile
    issues = [i for i in inspect_nwbfile(nwbfile_path=str(tmp_path / "x.nwb"))
              if i.importance.name in {"CRITICAL", "BEST_PRACTICE_VIOLATION"}]
    # The recording profile knows only subject_id. The exporter must not
    # fabricate age, sex or species just to silence NWB Inspector.
    subject_issues = [i for i in issues if "subject" in i.message.lower()]
    assert len(subject_issues) == 3, issues
    assert any("age" in i.message.lower() for i in subject_issues)
    assert any("sex" in i.message.lower() for i in subject_issues)
    assert any("species" in i.message.lower() for i in subject_issues)
    codec_issues = [i for i in issues if "codec" in i.message.lower()]
    if clean:
        assert not codec_issues, issues
    else:
        assert len(codec_issues) <= 1, issues
    assert len(issues) == len(subject_issues) + len(codec_issues), issues
    from pynwb import NWBHDF5IO
    with NWBHDF5IO(str(tmp_path / "x.nwb"), "r") as io:
        nwb = io.read()
        assert nwb.subject.subject_id == "m1"
        series = next(iter(nwb.acquisition.values()))
        assert series.format == "external"
        assert len(series.timestamps) == r.summary["frames"]["recorded"]
        import av

        video = tmp_path / Path(series.external_file[0])
        with av.open(str(video)) as container:
            codec_name = container.streams.video[0].codec_context.codec.canonical_name
        assert codec_name == {"H264": "h264", "FFV1": "ffv1", "H265": "hevc"}[codec]


def test_export_nwb_archive_transcodes_hevc(controller, make_rig, tmp_path, cli):
    rig = make_rig(1)
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration="00:00:03", codec="H265")
    cam.start()
    r = cam.wait_finished(timeout=300)
    proc = cli("export-nwb", r.path, "--archive", "--out", tmp_path / "a.nwb", env=rig.env)
    assert proc.returncode == 0
    rep = json.loads((tmp_path / "a.export_report.json").read_text())
    assert rep["transcoded"] is True and rep["psnr_gate"] == "pass"


def test_neuroconv_interface(controller, make_rig, camrec):
    nc = __import__("camrec.export.neuroconv", fromlist=["x"])
    rig = make_rig(1)
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration="00:00:02", codec="H264")
    cam.start()
    r = cam.wait_finished(timeout=300)
    iface = nc.RecorderVideoInterface(r.path)
    ts = iface.get_timestamps()[0]
    assert len(ts) == r.summary["frames"]["recorded"]


# ---------------------------------------------------------------- offload, schedules, alerts

def test_offload_verifies_before_any_delete(controller, make_rig, tmp_path, cli):
    rig = make_rig(1)
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration="00:00:02", codec="FFV1")
    cam.start()
    r = cam.wait_finished(timeout=300)
    dest = tmp_path / "nas"
    proc = cli("offload", r.path.parent, dest, env=rig.env)
    assert proc.returncode == 0
    assert r.path.exists(), "no deletion without --delete-source"
    (copy,) = recordings_in(dest)
    assert (copy.parent / "offload_manifest.sha256").exists()
    assert check_json(copy, env=rig.env)[0] == 0
    cli("offload", r.path.parent, dest, "--delete-source", env=rig.env, check=True)
    assert not r.path.exists()


def test_schedule_on_virtual_clock(controller, make_rig):
    rig = make_rig(1)
    sess = controller(rig).open_session(vendor="basler")
    cam = sess.add_camera("FAKE0001", subject_id="m1")
    cam.configure(codec="FFV1", schedule={"start_at": "19:00", "stop_at": "19:00:05", "repeat": "daily"})
    rig.set_wall_clock("2026-12-02T18:59:50")
    rig.advance_virtual_time(20.0)
    r = cam.wait_finished(timeout=300)
    assert r.stop_reason == "schedule"
    assert r.summary["schedule"]["missed_start"] is False


def test_alert_webhook_on_error(controller, make_rig, testing, tmp_path):
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        rig = make_rig(1, faults={"FAKE0001": testing.FaultPlan(disconnect_after_frames=30)})
        ctl = controller(rig)
        ctl.configure_alerts(webhook=f"http://127.0.0.1:{srv.server_port}/hook", min_severity="ERROR")
        cam = ctl.open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
        cam.configure(duration="00:00:05", codec="FFV1")
        cam.start()
        cam.wait_finished(timeout=300)
        assert any(a["event"] == "camera_lost" for a in got)
    finally:
        srv.shutdown()
