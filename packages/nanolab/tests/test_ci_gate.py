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
        expected = ["scope", "gradle"] if name in {"smoke", "recipes"} else "scope"
        assert jobs[name]["needs"] == expected
        assert "needs.scope.outputs.scope != 'reused'" in jobs[name]["if"]
    assert (
        "github.event.pull_request.head.repo.full_name == github.repository"
        in jobs["smoke"]["if"]
    )
    assert jobs["checks"]["strategy"]["matrix"]["package"] == [
        "nanolab",
        "edgelab",
        "tui-toolkit",
    ]


@pytest.mark.parametrize("fail", ["", "half", "rest", "missing"])
@pytest.mark.parametrize(
    ("package", "half"),
    [("nanolab", "soak"), ("edgelab", "one_shot/test_observation_workflow.py")],
)
def test_parallel_gate_requires_both_tests_and_coverage(tmp_path, fail, package, half):
    assert (ROOT / f"packages/{package}/tests" / half).exists()
    for name, script in {
        "pytest": """
half="packages/$PACKAGE/tests/$HALF"
[[ "$*" == *"-c packages/$PACKAGE/pyproject.toml"* ]] || exit 2
if [[ "$*" == *--ignore="$half"* ]]; then
    suite=rest
else
    [[ "$*" == *"$half"* ]] || exit 2
    suite=half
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
        ["bash", ROOT / "scripts/test-pure.sh", package],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "FAIL": fail,
            "PACKAGE": package,
            "HALF": half,
        },
        check=False,
    )
    assert sorted((tmp_path / "ran").read_text().splitlines()) == ["half", "rest"]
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


def test_gradle_cache_tracks_build_inputs():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    gradle = jobs["gradle"]
    assert "if" not in gradle  # Reused main merges must also seed the cache.
    lookup, seed = gradle["steps"][:2]
    assert lookup["with"]["lookup-only"] is True
    assert "head.repo.full_name == github.repository" in lookup["if"]
    assert "cache-hit != 'true'" in seed["if"]
    sdk = gradle["steps"][-1]["env"]
    assert sdk == jobs["smoke"]["steps"][-1]["env"]
    assert sdk["ORG_GRADLE_PROJECT_nanofaasProtocolSdkDir"].endswith("/.nanofaas/sdk")
    assert (
        "outputs.sdk-revision" in sdk["ORG_GRADLE_PROJECT_nanofaasProtocolSdkRevision"]
    )
    shared = seed["with"]
    assert shared["key"].startswith(shared["restore-keys"])
    assert "NANOFAAS_PLATFORM_REV" in shared["key"]
    assert "modules-2" in shared["path"] and "wrapper/dists" in shared["path"]
    for job in ("smoke", "recipes"):
        restore = next(
            step
            for step in jobs[job]["steps"]
            if "cache/restore@" in step.get("uses", "")
        )
        for field in ("path", "key"):
            assert restore["with"][field] == lookup["with"][field] == shared[field]
        assert "restore-keys" not in restore["with"]


@pytest.mark.parametrize(("error", "attempts"), [("HTTP 429", 2), ("Build failed", 1)])
def test_gradle_cache_retries_only_throttling(tmp_path, error, attempts):
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    script = jobs["gradle"]["steps"][-1]["run"]
    for folder in (".nanofaas-source", ".nanofaas-platform"):
        directory = tmp_path / folder
        directory.mkdir()
        wrapper = directory / "gradlew"
        wrapper.write_text(
            '#!/bin/bash\necho "$PWD" >> "$RUNNER_TEMP/calls"\n'
            'if [[ ! -e "$RUNNER_TEMP/attempt" ]]; then\n'
            '  touch "$RUNNER_TEMP/attempt"; echo "$ERROR"; exit 1\nfi\n'
        )
        wrapper.chmod(0o700)
    result = subprocess.run(
        [
            "bash",
            "-euo",
            "pipefail",
            "-c",
            "sleep() { :; }\n" + script,
        ],
        cwd=tmp_path,
        env={
            **os.environ,
            "RUNNER_TEMP": str(tmp_path),
            "ERROR": error,
            "ORG_GRADLE_PROJECT_nanofaasProtocolSdkDir": "sdk",
        },
        check=False,
    )
    calls = (tmp_path / "calls").read_text().splitlines()
    assert sum(line.endswith(".nanofaas-platform") for line in calls) == attempts
    assert (result.returncode == 0) == (attempts == 2)


@pytest.mark.parametrize(
    ("evidence", "change", "selected"),
    [
        ("success", "", []),
        ("success", "recipe", ["b.yaml"]),
        ("success", "workflow", ["a.yaml", "b.yaml"]),
        ("failure", "", ["a.yaml", "b.yaml"]),
        ("offline", "", ["a.yaml", "b.yaml"]),
        ("success", "missing-base", ["a.yaml", "b.yaml"]),
    ],
)
def test_recipe_validation_selection(tmp_path, evidence, change, selected):
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = workflow["jobs"]["recipes"]["steps"]
    assert steps[0]["with"]["fetch-depth"] == 2
    assert "GH_TOKEN" not in steps[-1].get("env", {})

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    ci = tmp_path / ".github/workflows/ci.yml"
    ci.parent.mkdir(parents=True)
    ci.write_text("original")
    presets = tmp_path / "packages/nanolab/src/nanolab/assets/presets/recipes"
    presets.mkdir(parents=True)
    for name in ("a.yaml", "b.yaml"):
        (presets / name).write_text(name)
    git("add", ".")
    git(
        "-c", "user.name=CI", "-c", "user.email=ci@example.org", "commit", "-qm", "base"
    )
    base = git("rev-parse", "HEAD")
    if change == "workflow":
        ci.write_text("changed")
    if change == "recipe":
        (presets / "b.yaml").write_text("changed")
    if change == "missing-base":
        base = "0" * 40
    subprocess.run(
        [
            "bash",
            "-euo",
            "pipefail",
            "-c",
            'gh() { [[ "$EVIDENCE" != offline ]] && echo "$EVIDENCE"; }\n'
            + steps[-2]["run"],
        ],
        cwd=tmp_path,
        env={
            **os.environ,
            "RUNNER_TEMP": str(tmp_path),
            "BASE_SHA": base,
            "GITHUB_REPOSITORY": "example/project",
            "EVIDENCE": evidence,
        },
        check=True,
    )
    paths = (tmp_path / "validate-presets").read_bytes().split(b"\0")
    assert [Path(item.decode()).name for item in paths if item] == selected
    assert "module-cost/*.yaml" in steps[-1]["run"]


def test_helm_is_installed_before_platform_contracts():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    steps = jobs["checks"]["steps"]
    contracts = next(
        i for i, s in enumerate(steps) if "-m nanofaas " in s.get("run", "")
    )
    assert any(
        s.get("uses", "").startswith("azure/setup-helm@") for s in steps[:contracts]
    )
