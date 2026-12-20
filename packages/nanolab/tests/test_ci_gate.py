"""Protect CI reuse and test partitions against accidental omissions."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def test_only_verified_main_merges_skip_the_existing_checks():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert workflow["run-name"] == "CI ${{ github.sha }}"
    jobs = workflow["jobs"]
    gate = jobs["scope"]
    assert gate["permissions"] == {"actions": "read", "contents": "read"}
    assert gate["steps"][-1]["uses"].startswith("Nanofaas/.github/actions/ci-scope@")
    for name in (
        "checks",
        "lint",
        "package",
        "plans",
        "pre-commit",
        "recipes",
        "smoke",
    ):
        assert jobs[name]["needs"] == "scope"
        assert "needs.scope.outputs.scope != 'reused'" in jobs[name]["if"]
    assert (
        "github.event.pull_request.head.repo.full_name == github.repository"
        in jobs["smoke"]["if"]
    )
    assert jobs["checks"]["strategy"]["matrix"]["package"] == ["nanolab", "tui-toolkit"]


@pytest.mark.parametrize("fail", ["", "one-shot", "rest", "missing"])
def test_parallel_gate_requires_both_tests_and_coverage(tmp_path, fail):
    for name, script in {
        "pytest": """
slow=packages/nanolab/tests/one_shot/test_observation_workflow.py
if [[ "$*" == *--ignore="$slow"* ]]; then
    suite=rest
else
    [[ "$*" == *"$slow"* ]] || exit 2
    suite=one-shot
fi
echo "$suite" >> ran
[[ "$FAIL" != "$suite" ]] || exit 1
[[ "$FAIL" == missing && "$suite" == rest ]] || echo "$suite" > "$COVERAGE_FILE"
""",
        "coverage": 'echo "$1" > combined',
    }.items():
        tool = tmp_path / name
        tool.write_text("#!/usr/bin/env bash\n" + script)
        tool.chmod(0o700)
    result = subprocess.run(
        ["bash", ROOT / "scripts/test-pure.sh"],
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "FAIL": fail},
        check=False,
    )
    assert sorted((tmp_path / "ran").read_text().splitlines()) == ["one-shot", "rest"]
    assert (result.returncode == 0) == (not fail)
    assert (tmp_path / "combined").exists() == (not fail)


def test_workspace_hooks_skipped_only_when_covered_by_package_matrix():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    checks = jobs["checks"]
    hooks = jobs["pre-commit"]["steps"][-1]
    assert set(hooks["env"]["SKIP"].split(",")) == {
        f"{tool}-{package}"
        for tool in ("basedpyright", "import-linter")
        for package in checks["strategy"]["matrix"]["package"]
    }
    for tool in ("basedpyright", "lint-imports"):
        assert any(tool in step.get("run", "") for step in checks["steps"])
