"""Phase 1 / Camera model library core: schema, matching, probe, qualification, unknown models,
exclusions (plan §5.6, design docs/design/camera_model_library.md)."""
import json

import pytest

pytestmark = pytest.mark.phase1

A2A = "basler/a2A2048-114umBAS"


def test_builtin_descriptor_exists_and_validates(models, tmp_path):
    assert A2A in models.builtin_ids()
    d = models.load(A2A)
    assert d.match.vendor == "basler" and d.match.model == "a2A2048-114umBAS"
    assert d.sensor.width_px == 2064 and d.sensor.height_px == 1552
    assert d.timing.tick_hz == 1e9
    errors = [i for i in models.validate(models.builtin_path(A2A)) if i.severity == "error"]
    assert errors == []


@pytest.mark.parametrize("mutation,key", [
    ({"schema_version": 99}, "schema_version"),
    ({"match": {"vendor": "basler"}}, "match.model"),                     # neither model nor glob
    ({"match": {"vendor": "basler", "model_glob": "*"}}, "match.model_glob"),
    ({"io": {"lines": [{"name": "Line1", "direction": "in", "kind": "opto_in",
                        "allowed_roles": ["trigger_in"]}]}}, "in.v_abs_max"),  # role without electrical data
])
def test_validator_reports_errors_by_key(models, tmp_path, mutation, key):
    base = models.load(A2A).to_dict()
    for k, v in mutation.items():
        base[k] = v
    path = tmp_path / "bad.toml"
    models.dump(base, path)
    issues = models.validate(path)
    assert any(i.severity == "error" and key in i.key for i in issues), [i.key for i in issues]


def test_cli_validate_exit_codes(cli, models, tmp_path):
    good = cli("models", "validate", models.builtin_path(A2A))
    assert good.returncode == 0
    bad = tmp_path / "bad.toml"
    bad.write_text('schema = "camdesc"\nschema_version = 1\nid = "x/y"\n')
    assert cli("models", "validate", bad).returncode != 0


def _info(models, **kw):
    base = dict(vendor="basler", model="a2A2048-114umBAS", firmware="1.0", interface="usb3", serial="X1")
    base.update(kw)
    return models.DeviceInfo(**base)


def test_matching_precedence_and_explain(models, tmp_path):
    user = tmp_path / "user"
    user.mkdir()
    d = models.load(A2A).to_dict()
    d["id"] = "basler/a2A2048-114umBAS-lab"
    d["revision"] = 1
    models.dump(d, user / "lab.toml")
    lib = models.Library(paths=[user])
    m = lib.match(_info(models))
    assert m.descriptor.id == "basler/a2A2048-114umBAS-lab", "user beats built-in at equal specificity"
    assert "built-in" in m.explain().lower()


def test_exact_tie_is_an_error(models, tmp_path):
    user = tmp_path / "user"
    user.mkdir()
    for name in ("a", "b"):
        d = models.load(A2A).to_dict()
        d["id"] = f"basler/tie-{name}"
        models.dump(d, user / f"{name}.toml")
    with pytest.raises(models.AmbiguousMatch):
        models.Library(paths=[user]).match(_info(models))


def test_family_glob_capped_at_l2(models, tmp_path):
    lib = models.Library(paths=[])
    m = lib.match(_info(models, model="a2A9999-999umBAS"))
    assert m.level_record in {"inferred", "provisional"}
    assert m.level_record not in {"L3", "L4"}


def test_probe_fills_fields_from_fake_camera(models, make_rig):
    rig = make_rig(1)
    res = models.probe("FAKE0001", env=rig.env, active=False)
    f = res.fields
    assert f["sensor.width_px"] == 64 and f["sensor.height_px"] == 48
    assert "Timestamp" in f["metadata.chunk_selectors"]
    assert {"Line1", "Line2", "Line3"} <= set(f["io.line_names"])
    assert res.conflicts == [] or all(c.key for c in res.conflicts)


def test_probe_reports_conflict_and_camera_wins(models, testing, make_rig):
    cams = [testing.FakeCameraSpec(serial="FAKE0001", vendor="basler", model="a2A2048-114umBAS",
                                   width=64, height=48, fps=30.0, pixel_format="Mono8", tick_hz=1e9,
                                   nodes={"ChunkSelector": ["Timestamp", "FrameID", "ExposureTime", "Gain"]})]
    rig = make_rig(cameras=cams)
    res = models.probe("FAKE0001", env=rig.env, active=False)
    keys = {c.key for c in res.conflicts}
    assert "metadata.chunks" in keys, "declared LineStatusAll/CounterValue missing on the camera"


def test_record_qualification_reaches_l3(models, make_rig):
    rig = make_rig(1)
    q = models.qualify("FAKE0001", scope="record", env=rig.env)
    assert {f"R{i}" for i in range(1, 9)} <= q.tests.keys()
    assert all(v in {"pass", "n/a"} for v in q.tests.values()), q.tests
    assert q.level == "L3"


def test_sync_qualification_s1_to_s3(models, testing, make_rig):
    rig = make_rig(1)
    dev = testing.SimulatedSyncDevice(board="avr", rig=rig)
    dev.wire("FAKE0001", trigger_line="Line2", exposure_line="Line3")
    q = models.qualify("FAKE0001", scope="sync", env=rig.env, sync_device=dev.url, roles=["trigger_in", "exposure_out"])
    for t in ("S1", "S2", "S3"):
        assert q.tests[t] == "pass", q.tests
    assert q.level == "L3"
    assert q.roles == {"trigger_in", "exposure_out"}


def test_editing_a_field_demotes(models, make_rig, tmp_path):
    rig = make_rig(1)
    lib_dir = tmp_path / "lib"
    lib = models.UserLibrary(lib_dir)
    d = lib.add_from_probe("FAKE0001", env=rig.env, id="basler/fake-a2a")
    lib.set_qualification(d.id, scope="record", level="L3")
    lib.edit(d.id, {"controls.exposure.min_us": 30.0})
    assert lib.get(d.id).qualification["record"]["level"] == "L1"


def test_unknown_model_records_provisionally(controller, testing, make_rig, errors):
    cams = [testing.FakeCameraSpec(serial="NEW0001", vendor="basler", model="a2A5328-15umBAS",
                                   width=64, height=48, fps=15.0, pixel_format="Mono8", tick_hz=1e9)]
    rig = make_rig(cameras=cams)
    sess = controller(rig).open_session(vendor="basler")
    cam = sess.add_camera("NEW0001", subject_id="m1")
    assert cam.descriptor_level("record") in {"provisional", "inferred"}
    cam.configure(duration="00:00:02", codec="FFV1")
    cam.start()
    s = cam.wait_finished(timeout=300).summary
    assert s["descriptor"]["level_record"] in {"provisional", "inferred"}
    assert s["joined"]["verified"] is True
    with pytest.raises(errors.ProfileError):
        cam.configure(roles={"trigger_in": "Line2"})   # no line roles without electrical data


@pytest.mark.parametrize("scan_type,interface,model", [
    ("linescan", "gige", "raL2048-48gm"),
    ("areascan", "bcon", "daA1600-60lm"),
    ("areascan", "cameralink", "acA2040-180km"),
    ("areascan", "usb3", "blaze-101"),          # 3D/ToF multi-part
])
def test_excluded_camera_types_are_rejected_with_reason(controller, testing, make_rig, errors,
                                                        scan_type, interface, model):
    spec = testing.FakeCameraSpec(serial="EXC0001", vendor="basler", model=model, width=64, height=48,
                                  fps=30.0, pixel_format="Mono8", tick_hz=1e9, scan_type=scan_type,
                                  interface=interface, multipart=(model.startswith("blaze")))
    rig = make_rig(cameras=[spec])
    sess = controller(rig).open_session(vendor="basler")
    listed = {c.serial: c for c in sess.available_cameras()}
    assert listed["EXC0001"].selectable is False and listed["EXC0001"].reason
    with pytest.raises(errors.ExcludedCamera):
        sess.add_camera("EXC0001", subject_id="m1")


def test_recording_stores_resolved_descriptor(controller, make_rig):
    rig = make_rig(1)
    cam = controller(rig).open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
    cam.configure(duration="00:00:02", codec="FFV1")
    cam.start()
    res = cam.wait_finished(timeout=300)
    d = res.summary["descriptor"]
    assert d["id"] == A2A and d["revision"] >= 1 and len(d["content_hash"]) == 64
    assert (res.path / "camera_model.resolved.toml").read_text().startswith("schema")


def test_models_cli_json(cli, make_rig):
    rig = make_rig(1)
    data = json.loads(cli("models", "list", "--json", env=rig.env, check=True).stdout)
    assert any(m["id"] == A2A for m in data)
    probe = json.loads(cli("models", "probe", "FAKE0001", "--json", env=rig.env, check=True).stdout)
    assert probe["fields"]["sensor.width_px"] == 64
