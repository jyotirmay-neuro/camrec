"""Portable builds retain wheel licence files and expose unresolved review items."""

import hashlib
import importlib.util
import json
from pathlib import Path


def _collector():
    script = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "generate_licenses.py"
    spec = importlib.util.spec_from_file_location("generate_licenses", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.collect


def _approve(bundle):
    notices = bundle / "THIRD_PARTY_LICENSES"
    (notices / "sample-1").mkdir(exist_ok=True)
    (notices / "sample-1" / "LICENSE").write_text("MIT licence")
    (notices / "review.txt").write_text("native and Qt source evidence")
    (notices / "native_binary_inventory.json").write_text(json.dumps({"files": []}))
    (notices / "approval.json").write_text(json.dumps({
        "approved": True, "reviewer": "test reviewer", "date": "2026-12-13",
        "inventory_sha256": hashlib.sha256((notices / "inventory.json").read_bytes()).hexdigest(),
        "native_sha256": hashlib.sha256((notices / "native_binary_inventory.json").read_bytes()).hexdigest(),
        "qt_sha256": hashlib.sha256((notices / "review.txt").read_bytes()).hexdigest(),
    }))
    (notices / "distribution_evidence.json").write_text(json.dumps({
        "cpython_notices": "THIRD_PARTY_LICENSES/review.txt",
        "native_library_notices": "THIRD_PARTY_LICENSES/native_binary_inventory.json",
        "qt_source_or_offer": "THIRD_PARTY_LICENSES/review.txt",
        "licence_review_approved": "THIRD_PARTY_LICENSES/approval.json",
    }))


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
    assert any("unknown 2.0: licence expression is unverified" in item
               for item in report["review_required"])
    assert any("unknown 2.0: no copied licence notice" in item
               for item in report["review_required"])


def test_legacy_pinned_package_uses_notice_and_checked_metadata(tmp_path):
    site = tmp_path / "site"
    legacy = site / "pyserial-3.5.dist-info"
    legacy.mkdir(parents=True)
    (legacy / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: pyserial\nVersion: 3.5\nLicense: BSD\n",
        encoding="utf-8")
    out = tmp_path / "out"
    report = _collector()(site, out)
    assert (out / "pyserial-3.5" / "LICENSE.txt").is_file()
    row = report["packages"][0]
    assert row["license_expression"] == "BSD-3-Clause"
    assert row["license_provenance"].endswith("/v3.5/LICENSE.txt")
    assert not any("pyserial" in item for item in report["review_required"])


def test_qt_wheel_without_license_file_gets_lgpl_notices(tmp_path):
    site = tmp_path / "site"
    wheel = site / "PySide6_Essentials-6.12.1.dist-info"
    wheel.mkdir(parents=True)
    (wheel / "METADATA").write_text(
        "Metadata-Version: 2.4\nName: PySide6_Essentials\nVersion: 6.12.1\n"
        "License-Expression: LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only\n",
        encoding="utf-8")
    out = tmp_path / "out"
    report = _collector()(site, out)
    row = report["packages"][0]
    assert set(row["license_files"]) == {"LGPL-3.0.txt", "GPL-3.0.txt"}
    assert (out / "PySide6_Essentials-6.12.1" / "LGPL-3.0.txt").is_file()
    assert not any("PySide6_Essentials" in item for item in report["review_required"])


def test_qt_lgpl_alternative_is_not_treated_as_gpl_only(tmp_path):
    script = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "check_distribution.py"
    spec = importlib.util.spec_from_file_location("check_distribution", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    bundle = tmp_path / "bundle"
    notices = bundle / "THIRD_PARTY_LICENSES"
    notices.mkdir(parents=True)
    row = {"name": "PySide6_Essentials", "version": "6.12.1",
           "license_expression": "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only",
           "license_files": ["LGPL.txt"]}
    (notices / "inventory.json").write_text(json.dumps({"packages": [row], "review_required": []}))
    (notices / "PySide6_Essentials-6.12.1").mkdir()
    (notices / "PySide6_Essentials-6.12.1" / "LGPL.txt").write_text("LGPL")
    (notices / "LGPL-3.0.txt").write_text("LGPL")
    (notices / "GPL-3.0.txt").write_text("GPL")
    _approve(bundle)
    assert module.check(bundle) == []
    row["license_expression"] = "GPL-3.0-only"
    (notices / "inventory.json").write_text(json.dumps({"packages": [row], "review_required": []}))
    assert any("licence expression needs review" in item for item in module.check(bundle))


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
    _approve(bundle)
    assert module.check(bundle) == []
    (bundle / "runtime").mkdir()
    (bundle / "runtime" / "camera.dll").write_bytes(b"original")
    manifest = {"files": [{"path": "camera.dll",
                           "sha256": hashlib.sha256(b"original").hexdigest()}]}
    (notices / "native_binary_inventory.json").write_text(json.dumps(manifest))
    review = json.loads((notices / "approval.json").read_text())
    review["native_sha256"] = hashlib.sha256(
        (notices / "native_binary_inventory.json").read_bytes()).hexdigest()
    (notices / "approval.json").write_text(json.dumps(review))
    assert module.check(bundle) == []
    (bundle / "runtime" / "camera.dll").write_bytes(b"changed")
    assert any("native binary changed since review" in p for p in module.check(bundle))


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
    _approve(bundle)
    (bundle / "runtime/lib/python3.12/site-packages/imageio_ffmpeg/binaries").mkdir(parents=True)
    assert any("bundled ffmpeg executable" in problem for problem in module.check(bundle))
