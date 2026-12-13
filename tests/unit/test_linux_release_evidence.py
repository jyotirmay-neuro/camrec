"""An approved Linux package must match the reviewed dependency set."""

import importlib.util
import json
from pathlib import Path

import pytest


def _preparer():
    repo = Path(__file__).resolve().parents[2]
    script = repo / "packaging/linux/prepare_evidence.py"
    spec = importlib.util.spec_from_file_location("prepare_evidence", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return repo, module.prepare


def test_reviewed_linux_packages_are_bound_to_bundle(tmp_path):
    repo, prepare = _preparer()
    expected = json.loads((repo / "packaging/linux/reviewed_packages_v0.1.json").read_text())
    notices = tmp_path / "THIRD_PARTY_LICENSES"
    notices.mkdir()
    rows = [{"name": name, "version": version, "license_expression": expression}
            for name, version, expression in expected]
    (notices / "inventory.json").write_text(json.dumps({"packages": rows, "review_required": []}))
    (notices / "native_binary_inventory.json").write_text('{"files": []}')
    (notices / "CPYTHON-LICENSE.txt").write_text("CPython licence")
    prepare(tmp_path)
    approval = json.loads((notices / "approval.json").read_text())
    assert approval["approved"] is True
    assert len(approval["native_sha256"]) == 64
    assert (notices / "QT_SOURCE_OFFER.txt").is_file()
    assert (notices / "distribution_evidence.json").is_file()
    rows[0]["version"] = "changed"
    (notices / "inventory.json").write_text(json.dumps({"packages": rows, "review_required": []}))
    with pytest.raises(ValueError, match="differs"):
        prepare(tmp_path)
