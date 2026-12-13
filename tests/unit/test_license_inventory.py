"""Portable builds retain wheel licence files and expose unresolved review items."""

import importlib.util
import json
from pathlib import Path


def _collector():
    script = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "generate_licenses.py"
    spec = importlib.util.spec_from_file_location("generate_licenses", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.collect


def test_inventory_copies_declared_file_and_flags_missing_metadata(tmp_path):
    site = tmp_path / "site"
    known = site / "sample-1.0.dist-info"
    (known / "licenses").mkdir(parents=True)
    (known / "METADATA").write_text(
        "Metadata-Version: 2.4\nName: sample\nVersion: 1.0\n"
        "License-Expression: MIT\nLicense-File: LICENSE\n", encoding="utf-8")
    (known / "licenses" / "LICENSE").write_text("Example licence\n", encoding="utf-8")
    unknown = site / "unknown-2.0.dist-info"
    unknown.mkdir()
    (unknown / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: unknown\nVersion: 2.0\n", encoding="utf-8")
    out = tmp_path / "out"
    report = _collector()(site, out)
    assert (out / "sample-1.0" / "LICENSE").read_text() == "Example licence\n"
    assert any("unknown 2.0: no PEP 639 License-Expression" in item
               for item in report["review_required"])
    assert any("unknown 2.0: no copied PEP 639 licence file" in item
               for item in report["review_required"])


def test_public_distribution_gate_fails_closed_until_evidence_is_inside_bundle(tmp_path):
    script = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "check_distribution.py"
    spec = importlib.util.spec_from_file_location("check_distribution", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    bundle = tmp_path / "bundle"
    notices = bundle / "THIRD_PARTY_LICENSES"
    notices.mkdir(parents=True)
    (notices / "inventory.json").write_text(json.dumps({"packages": [{"name": "sample", "version": "1",
        "license_expression": "MIT", "license_files": ["LICENSE"]}], "review_required": []}))
    assert any("distribution_evidence.json is missing" in p for p in module.check(bundle))
    (notices / "distribution_evidence.json").write_text(json.dumps({
        key: "../outside.txt" for key in module.REQUIRED_EVIDENCE}))
    assert module.check(bundle)
    (notices / "review.txt").write_text("Reviewed notices")
    (notices / "distribution_evidence.json").write_text(json.dumps({
        key: "THIRD_PARTY_LICENSES/review.txt" for key in module.REQUIRED_EVIDENCE}))
    assert module.check(bundle) == []


def test_linux_distribution_gate_rejects_bundled_ffmpeg(tmp_path):
    script = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "check_distribution.py"
    spec = importlib.util.spec_from_file_location("check_distribution", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    bundle = tmp_path / "bundle"
    notices = bundle / "THIRD_PARTY_LICENSES"
    notices.mkdir(parents=True)
    (notices / "inventory.json").write_text(json.dumps({"packages": [{"name": "sample", "version": "1",
        "license_expression": "MIT", "license_files": ["LICENSE"]}], "review_required": []}))
    (notices / "review.txt").write_text("Reviewed notices")
    (notices / "distribution_evidence.json").write_text(json.dumps({
        key: "THIRD_PARTY_LICENSES/review.txt" for key in module.REQUIRED_EVIDENCE}))
    (bundle / "runtime/lib/python3.12/site-packages/imageio_ffmpeg/binaries").mkdir(parents=True)
    assert any("bundled ffmpeg executable" in problem for problem in module.check(bundle))
