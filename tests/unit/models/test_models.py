"""Unit tests for the camera model library (Phase 1 Task 8): schema helpers, validator, matching, probe
conflicts, the user library's demotion rules, controller integration, and the CLI."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from camrec import models
from camrec.controller import Controller
from camrec.errors import CamrecError, ProfileError
from camrec.models import schema
from camrec.models.match import firmware_in_range
from camrec.models.probe import find_conflicts
from camrec.models.qualify import unwrap_ticks
from camrec.testing import FakeCameraSpec, FakeRig

A2A = "basler/a2A2048-114umBAS"


@pytest.fixture(autouse=True)
def isolated_user_library(tmp_path, monkeypatch):
    """Never read or write the real per-user camera library."""
    monkeypatch.setenv("CAMREC_PORTABLE", str(tmp_path / "portable"))


def a2a(serial="FAKE0001", **kw):
    base = dict(vendor="basler", model="a2A2048-114umBAS", width=64, height=48, fps=30.0, pixel_format="Mono8",
                tick_hz=1e9)
    base.update(kw)
    return FakeCameraSpec(serial=serial, **base)


def info(**kw):
    base = dict(vendor="basler", model="a2A2048-114umBAS", firmware="1.0", interface="usb3", serial="X1")
    base.update(kw)
    return models.DeviceInfo(**base)


def write(tmp_path, data, name="d.toml"):
    path = tmp_path / name
    models.dump(data, path)
    return path


def errors_of(path):
    return {i.key for i in models.validate(path) if i.severity == "error"}


# ---------------------------------------------------------------------------- schema helpers

def test_merge_child_wins_and_lists_are_replaced():
    parent = {"a": {"x": 1, "y": [1, 2]}, "b": 1}
    child = {"a": {"y": [3]}, "c": 2}
    assert schema.merge(parent, child) == {"a": {"x": 1, "y": [3]}, "b": 1, "c": 2}
    assert parent == {"a": {"x": 1, "y": [1, 2]}, "b": 1}, "merge never mutates its inputs"


def test_content_hash_ignores_meta_provenance_qualification_and_revision():
    d = models.load(A2A).to_dict()
    h = schema.content_hash(d)
    d2 = {**d, "revision": 9, "meta": {"title": "x"}, "provenance": {}, "qualification": {"record": {"level": "L3"}}}
    assert schema.content_hash(d2) == h
    d2["sensor"] = {**d["sensor"], "width_px": 1}
    assert schema.content_hash(d2) != h


@pytest.mark.parametrize("key,scope", [("controls.exposure.min_us", "record"), ("sensor.width_px", "record"),
                                       ("io.lines", "sync"), ("trigger.overlap", "sync"),
                                       ("metadata.frame_id_counts_internal_drops", "sync")])
def test_field_scope(key, scope):
    assert schema.field_scope(key) == scope


def test_dumps_puts_the_header_first():
    text = schema.dumps({"sensor": {"width_px": 1}, "id": "a/b", "schema_version": 1, "schema": "camdesc"})
    assert text.startswith('schema = "camdesc"\nschema_version = 1\nid = "a/b"')


def test_unwrap_ticks():
    raw = [2**32 - 20, 2**32 - 10, 0, 10, 20]
    assert unwrap_ticks(raw, 32) == [2**32 - 20, 2**32 - 10, 2**32, 2**32 + 10, 2**32 + 20]
    assert unwrap_ticks(raw, 64) == raw


def test_firmware_ranges():
    assert firmware_in_range("1.2.3", None) == (True, 0)
    assert firmware_in_range("1.2.3", ">=1.2") == (True, 1)
    assert firmware_in_range("1.2.3", ">=1.0,<2.0") == (True, 2)
    assert firmware_in_range("2.0", ">=1.0,<2.0")[0] is False


# ---------------------------------------------------------------------------- validator

def test_builtin_descriptors_all_validate():
    for did in models.builtin_ids():
        assert errors_of(models.builtin_path(did)) == set(), did


def test_to_fill_voltage_is_a_warning_and_missing_is_an_error(tmp_path):
    issues = models.validate(models.builtin_path(A2A))
    assert any(i.severity == "warning" and i.key == "io.lines.0.in.v_abs_max" for i in issues)
    d = models.load(A2A).to_dict()
    del d["io"]["lines"][0]["in"]["v_abs_max"]
    assert "io.lines.0.in.v_abs_max" in errors_of(write(tmp_path, d))


def test_output_role_needs_pullup_limit(tmp_path):
    d = models.load(A2A).to_dict()
    del d["io"]["lines"][1]["out"]["pullup_v_max"]
    assert any("io.lines.1.out" in k for k in errors_of(write(tmp_path, d)))


@pytest.mark.parametrize("glob", ["*", "a*", "?2A*"])
def test_glob_needs_a_literal_prefix(tmp_path, glob):
    d = models.load(A2A).to_dict()
    d["match"] = {"vendor": "basler", "model_glob": glob, "interfaces": ["usb3"]}
    assert "match.model_glob" in errors_of(write(tmp_path, d))


def test_newest_buffer_modes_are_refused(tmp_path):
    d = models.load(A2A).to_dict()
    d["transport"]["buffers"]["handling_mode"] = "NewestOnly"
    assert any(k.startswith("transport.buffers") for k in errors_of(write(tmp_path, d)))


def test_declared_tick_needs_provenance(tmp_path):
    d = models.load(A2A).to_dict()
    del d["inherits"]                   # resolved already; a parent would bring its own provenance back
    d["provenance"] = {}
    assert "timing.tick_hz" in errors_of(write(tmp_path, d))


def test_newer_schema_version_says_update(tmp_path):
    d = models.load(A2A).to_dict()
    d["schema_version"] = 2
    msgs = [i.message for i in models.validate(write(tmp_path, d)) if i.key == "schema_version"]
    assert msgs and "newer" in msgs[0]


def test_unknown_parent_is_an_error(tmp_path):
    d = models.load(A2A).to_dict()
    d["inherits"] = "basler/_dialect/nope"
    assert "inherits" in errors_of(write(tmp_path, d))


# ---------------------------------------------------------------------------- matching

def test_exact_builtin_match_is_declared_l1():
    m = models.Library(paths=[]).match(info())
    assert m.descriptor.id == A2A and m.kind == "exact"
    assert (m.level_record, m.level_sync) == ("L1", "L1")


def test_glob_match_is_inferred_and_unknown_vendor_provisional():
    lib = models.Library(paths=[])
    m = lib.match(info(model="a2A1920-160umBAS"))
    assert m.kind == "glob" and m.descriptor.id == "basler/_family/ace2-usb-mono"
    assert m.level("record") == m.level("sync") == "inferred"
    p = lib.match(info(vendor="acme", model="Z1"))
    assert p.kind == "provisional" and p.level_record == "provisional"
    assert p.descriptor.get("pixel.formats")[0]["pfnc"] == "Mono8", "generic preset"


def test_wrong_interface_or_route_is_rejected():
    lib = models.Library(paths=[])
    assert lib.match(info(interface="gige")).kind == "provisional"
    assert lib.match(info(), route="pyspin").kind == "provisional"
    assert lib.match(info(), route="fake").kind == "exact", "the fake rig stands in for any route"


def test_firmware_range_beats_open_range(tmp_path):
    d = models.load(A2A).to_dict()
    d["id"], d["match"]["firmware"] = "basler/a2a-fw", ">=1.0,<2.0"
    write(tmp_path, d)
    m = models.Library(paths=[tmp_path]).match(info())
    assert m.descriptor.id == "basler/a2a-fw"
    assert models.Library(paths=[tmp_path]).match(info(firmware="3.0")).descriptor.id == A2A


def test_unit_overlay_merges_onto_the_match(tmp_path):
    overlay = {"schema": "camdesc", "schema_version": 1, "id": "basler/units/X1", "revision": 1,
               "kind": "unit_overlay",
               "match": {"vendor": "basler", "model": "a2A2048-114umBAS", "serials": ["X1"], "interfaces": ["usb3"]},
               "defaults": {"exposure_us": 4000}}
    write(tmp_path, overlay)
    lib = models.Library(paths=[tmp_path])
    m = lib.match(info())
    assert m.descriptor.id == A2A and m.overlay is not None
    assert m.descriptor.get("defaults.exposure_us") == 4000
    assert lib.match(info(serial="X2")).descriptor.get("defaults.exposure_us") == 10000


# ---------------------------------------------------------------------------- probe

def test_conflicts_for_lines_and_mono8():
    d = models.load(A2A)
    fields = {"sensor.width_px": 2064, "sensor.height_px": 1552, "io.line_names": ["Line1"],
              "pixel.vendor_formats": ["Mono12"],
              "metadata.chunk_selectors": [c["selector"] for c in d.get("metadata.chunks").values()]}
    keys = {c.key for c in find_conflicts(d, fields)}
    assert keys == {"io.lines", "pixel.formats"}


def test_active_probe_reads_back_and_restores(tmp_path):
    rig = FakeRig(cameras=[a2a()], workdir=tmp_path / "rig")
    res = models.probe("FAKE0001", env=rig.env, active=True)
    assert res.active["binning.factors_read_back"] == [1, 2, 3, 4]
    assert "timestamp" in res.active["metadata.fields_delivered"]
    assert res.to_dict()["descriptor"] == A2A


def test_probe_unknown_serial(tmp_path):
    rig = FakeRig(cameras=[a2a()], workdir=tmp_path / "rig")
    with pytest.raises(CamrecError, match="not found"):
        models.probe("NOPE", env=rig.env)


def test_sync_qualification_requires_a_wired_device(tmp_path):
    rig = FakeRig(cameras=[a2a()], workdir=tmp_path / "rig")
    q = models.qualify("FAKE0001", scope="sync", env=rig.env)
    assert q.level != "L3"
    assert set(q.tests) == {"S1", "S2", "S3"}
    assert set(q.tests.values()) == {"not run"}


# ---------------------------------------------------------------------------- user library

@pytest.fixture
def userlib(tmp_path):
    rig = FakeRig(cameras=[a2a()], workdir=tmp_path / "rig")
    lib = models.UserLibrary(tmp_path / "lib")
    d = lib.add_from_probe("FAKE0001", env=rig.env, id="basler/fake-a2a")
    return lib, d


def test_add_from_probe(userlib):
    lib, d = userlib
    assert d.get("sensor.width_px") == 64 and d.get("timing.tick_hz") == 1e9
    assert d.data["inherits"] == "basler/_dialect/ace2-usb"
    assert d.level("record") == "L1"
    assert d.get("provenance")["sensor.width_px"]["src"] == "probe"
    with pytest.raises(ValueError):
        lib.add(d.raw)


def test_sync_edit_demotes_sync_only(userlib):
    lib, d = userlib
    lib.set_qualification(d.id, "record", "L3")
    lib.set_qualification(d.id, "sync", "L3")
    e = lib.edit(d.id, {"trigger.overlap": "never"})
    assert e.qualification["record"]["level"] == "L3"
    assert e.qualification["sync"]["level"] == "L1"
    assert e.revision == d.revision + 1


def test_meta_edit_keeps_revision_and_levels(userlib):
    lib, d = userlib
    lib.set_qualification(d.id, "record", "L3")
    e = lib.edit(d.id, {"meta.notes": "relabelled"})
    assert e.revision == d.revision and e.qualification["record"]["level"] == "L3"


# ---------------------------------------------------------------------------- controller

def test_session_levels_and_roles_gate(tmp_path):
    rig = FakeRig(cameras=[a2a(width=2064, height=1552)], workdir=tmp_path / "rig")
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    try:
        cam = ctl.open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
        assert cam.descriptor_level("record") == "L1"
        with pytest.raises(ProfileError, match="roles"):
            cam.configure(roles={"trigger_in": "Line2"})
        cam.configure(roles={})                 # clearing roles is always allowed
    finally:
        ctl.close()


def test_roles_need_electrical_data_even_at_l3(tmp_path):
    rig = FakeRig(cameras=[a2a()], workdir=tmp_path / "rig")
    d = models.load(A2A).to_dict()
    d["id"] = "basler/a2a-lab"
    d["qualification"] = {"sync": {"level": "L3"}}
    d["io"]["lines"][1]["in"]["v_abs_max"] = 30.0
    (tmp_path / "lib").mkdir()
    write(tmp_path / "lib", d)
    ctl = Controller(output_dir=tmp_path / "out", env=rig.env)
    ctl._library = models.Library(paths=[tmp_path / "lib"])
    try:
        cam = ctl.open_session(vendor="basler").add_camera("FAKE0001", subject_id="m1")
        assert cam.descriptor_level("sync") == "L3"
        cam.configure(roles={"trigger_in": "Line2", "exposure_out": "Line3"})
        with pytest.raises(ProfileError, match="v_abs_max"):
            cam.configure(roles={"trigger_in": "Line1"})
        with pytest.raises(ProfileError, match="not allowed"):
            cam.configure(roles={"exposure_out": "Line1"})
        with pytest.raises(ProfileError, match="not a line"):
            cam.configure(roles={"trigger_in": "Line9"})
    finally:
        ctl.close()


# ---------------------------------------------------------------------------- CLI

def _cli(*args, env=None):
    import os
    return subprocess.run([sys.executable, "-m", "camrec", "models", *map(str, args)], capture_output=True,
                          text=True, env={**os.environ, **(env or {})}, timeout=120)


def test_cli_export_import_show(tmp_path):
    env = {"CAMREC_PORTABLE": str(tmp_path / "portable")}
    out = tmp_path / "a2a.toml"
    assert _cli("export", A2A, out, env=env).returncode == 0
    text = out.read_text(encoding="utf-8")
    out.write_text(text.replace(f'id = "{A2A}"', 'id = "basler/mine"'), encoding="utf-8")
    r = _cli("import", out, env=env)
    assert r.returncode == 0, r.stderr
    rows = json.loads(_cli("list", "--json", env=env).stdout)
    assert {"basler/mine", A2A} <= {row["id"] for row in rows}
    shown = _cli("show", "basler/mine", "--json", env=env)
    assert json.loads(shown.stdout)["sensor"]["width_px"] == 2064
