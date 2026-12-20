from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from sonata_engine import UnknownRetainedResourceError
from typer.testing import CliRunner

import nanolab.cli.product as product_module
import nanolab.cli.release as release_cli
from nanolab.app.main import app
from nanolab.release.model import GitState
from nanolab.workspace.paths import ToolPaths, discover_tool_root


@pytest.mark.parametrize("command", ["prepare", "plan", "run"])
def test_release_help_exposes_only_local_operations(command):
    group = next(group for group in app.registered_groups if group.name == "release")
    assert group.typer_instance is not None
    assert {c.name for c in group.typer_instance.registered_commands} == {
        "prepare",
        "plan",
        "run",
    }
    result = CliRunner().invoke(app, ["release", command, "--help"])
    assert result.exit_code == 0, result.output


def test_platform_plan_has_no_source_catalog_options():
    result = CliRunner().invoke(app, ["release", "plan", "--help"])
    assert result.exit_code == 0
    assert "--profile-root" in result.output
    for option in ("--bom", "--nanofaas-root", "--functions-root", "--sdks-root"):
        assert option not in result.output


@pytest.mark.nanofaas
def test_release_prepare_requires_clean_source_before_version_changes(
    monkeypatch,
) -> None:
    called = False
    monkeypatch.setattr(
        release_cli,
        "git_state",
        lambda _root: GitState(commit="a" * 40, clean=False),
    )

    def prepare(_root, _version):
        nonlocal called
        called = True

    monkeypatch.setattr(release_cli, "prepare_version", prepare)

    result = CliRunner().invoke(app, ["release", "prepare", "0.18.0"])

    assert result.exit_code != 0
    assert "clean Git tree" in result.output
    assert called is False


@pytest.mark.nanofaas
def test_release_prepare_delegates_to_curated_version_preparation(monkeypatch) -> None:
    seen: list[tuple[Path, str]] = []
    monkeypatch.setattr(
        release_cli,
        "git_state",
        lambda _root: GitState(commit="a" * 40, clean=True),
    )
    monkeypatch.setattr(
        release_cli,
        "prepare_version",
        lambda root, version: seen.append((root, version)) or (root / "build.gradle",),
    )

    result = CliRunner().invoke(app, ["release", "prepare", "v0.18.0"])

    assert result.exit_code == 0, result.output
    assert seen == [(release_cli.default_tool_paths().nanofaas_root, "v0.18.0")]
    assert "build.gradle" in result.output
    assert "commit" in result.output.lower()


@pytest.fixture
def release_cli_harness(monkeypatch, tmp_path):
    """Use a historical Sonata retention record without running an Azure workflow."""
    presets = discover_tool_root()
    scenario = presets / "scenarios/release.yaml"
    version = yaml.safe_load(scenario.read_text())["release"]["version"].removeprefix(
        "v"
    )
    environment = presets / "environments/azure-release.yaml.example"
    release_dir = tmp_path / "releases" / version
    paths = ToolPaths.from_roots(tmp_path, presets)
    monkeypatch.setattr(product_module, "default_tool_paths", lambda: paths)

    def seed_journal():
        release_dir.mkdir(parents=True)
        record = {
            "kind": "retained",
            "resource": "Acquire release stack VM",
            "order": 0,
            "value": {
                "name": "nanofaas-azure-release",
                "host": "10.0.0.1",
                "user": "azureuser",
                "home": "/home/azureuser",
            },
        }
        (release_dir / "sonata.jsonl").write_text(json.dumps(record) + "\n")

    def invoke(*extra):
        return CliRunner().invoke(
            app,
            [
                "run",
                str(scenario),
                "--environment",
                str(environment),
                "--run-dir",
                str(tmp_path),
                *extra,
            ],
        )

    return SimpleNamespace(
        invoke=invoke,
        monkeypatch=monkeypatch,
        release_dir=release_dir,
        seed_journal=seed_journal,
    )


def _teardown_harness(release_cli_harness, destroyed: list[str]):
    """Point the CLI at a provider that records what it tore down."""

    class _Recorder:
        def teardown(self, request):
            destroyed.append(getattr(request, "name", "?"))
            return SimpleNamespace(return_code=0, stdout="", stderr="")

        def __getattr__(self, name):
            def reject(*_args, **_kwargs):
                raise AssertionError(f"teardown reached the cloud: {name}")

            return reject

    release_cli_harness.monkeypatch.setattr(
        product_module, "provider_for", lambda *_a, **_k: _Recorder()
    )


def test_teardown_releases_what_a_kept_run_left_behind(release_cli_harness) -> None:
    """--keep's counterpart: the resources the journal still records as held."""
    release_cli_harness.seed_journal()
    destroyed: list[str] = []
    _teardown_harness(release_cli_harness, destroyed)

    result = release_cli_harness.invoke("--teardown")

    assert result.exit_code == 0, result.output
    assert destroyed == ["nanofaas-azure-release"]


def test_teardown_finds_a_kept_superseded_journal(release_cli_harness) -> None:
    release_cli_harness.seed_journal()
    superseded = release_cli_harness.release_dir.with_name(
        f"{release_cli_harness.release_dir.name}.superseded-test"
    )
    release_cli_harness.release_dir.rename(superseded)
    destroyed: list[str] = []
    _teardown_harness(release_cli_harness, destroyed)

    result = release_cli_harness.invoke("--teardown")

    assert result.exit_code == 0, result.output
    assert destroyed == ["nanofaas-azure-release"]


def test_teardown_reports_in_vm_resources_without_failing(
    release_cli_harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In-VM state the teardown cannot rebuild is a note, not a failure.

    Buildx builders, the registry tunnel and the staged source are recorded as
    retained but live inside the VMs this command destroys. Exiting non-zero
    every time would train the operator to ignore the one run that mattered.
    """
    release_cli_harness.seed_journal()
    destroyed: list[str] = []
    _teardown_harness(release_cli_harness, destroyed)
    monkeypatch.setattr(
        product_module,
        "release_retained",
        lambda *_a, **_k: (_ for _ in ()).throw(
            UnknownRetainedResourceError(
                "journal records retained resources the caller did not supply: "
                "Acquire release-amd64-v9.9.9 buildx builder"
            )
        ),
    )

    result = release_cli_harness.invoke("--teardown")

    assert result.exit_code == 0, result.output
    assert "release-amd64-v9.9.9 buildx builder" in result.output
    assert "went with them" in result.output


def test_teardown_is_idempotent(release_cli_harness) -> None:
    release_cli_harness.seed_journal()
    destroyed: list[str] = []
    _teardown_harness(release_cli_harness, destroyed)

    assert release_cli_harness.invoke("--teardown").exit_code == 0
    assert release_cli_harness.invoke("--teardown").exit_code == 0

    assert destroyed == ["nanofaas-azure-release"]


def test_teardown_without_a_journal_says_so_and_touches_nothing(
    release_cli_harness,
) -> None:
    destroyed: list[str] = []
    _teardown_harness(release_cli_harness, destroyed)

    result = release_cli_harness.invoke("--teardown")

    assert result.exit_code == 0, result.output
    assert destroyed == []
    assert "nothing" in result.output.lower()


@pytest.mark.parametrize(
    "flag", ["--resume", "--keep", "--only=x", "--from=x", "--until=x"]
)
def test_teardown_refuses_flags_that_describe_running_a_workflow(
    flag: str, release_cli_harness
) -> None:
    result = release_cli_harness.invoke("--teardown", flag)

    assert result.exit_code != 0
    assert "--teardown" in result.output
    assert "Traceback" not in result.output
