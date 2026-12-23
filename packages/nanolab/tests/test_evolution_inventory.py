"""Keep the frozen capability inventory attached to the public entry points."""

import json
import runpy
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SNAPSHOT = ROOT / "docs/testing/evolution-20261223/baseline-inventory.json"


def assert_inventory(discover):
    actual = json.loads(json.dumps(discover(), default=str))
    expected = json.loads(SNAPSHOT.read_text())
    assert actual == expected, "Update and verify the workflow inventory and E2E matrix"


def test_public_workflows_match_frozen_inventory():
    discover = runpy.run_path(str(ROOT / "scripts/evolution-inventory.py"))["inventory"]
    assert_inventory(discover)


def test_inventory_guard_detects_an_unlisted_workflow(tmp_path, monkeypatch):
    namespace = runpy.run_path(str(ROOT / "scripts/evolution-inventory.py"))
    discover = namespace["inventory"]
    source = discover.__globals__["discover_tool_root"]()
    for folder in ("scenarios", "recipes", "environments"):
        shutil.copytree(source / folder, tmp_path / folder)
    (tmp_path / "scenarios/new-workflow.yaml").write_text(
        "workflow: validate\nbackend: container\nfunctions: [word-stats-java]\n"
    )
    monkeypatch.setitem(discover.__globals__, "discover_tool_root", lambda: tmp_path)
    with pytest.raises(AssertionError, match="workflow inventory"):
        assert_inventory(discover)
