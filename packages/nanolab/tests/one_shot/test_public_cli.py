import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import yaml
from sonata_engine import Workflow

import nanolab.runner as runner_module
from nanolab.application.inputs import load_scenario
from nanolab.plans.dispatch import build_scenario_workflow
from nanolab.workspace.paths import ToolPaths

pytestmark = pytest.mark.usefixtures("simulated_one_shot_host")


@pytest.mark.parametrize("name", ["calibration", "qualification", "experiment"])
def test_cli_routes_one_shot_to_dedicated_builder_with_run_directory(
    tmp_path, monkeypatch, name
):
    calls = []

    def build(config, environment, **kwargs):
        calls.append(kwargs)
        return Workflow("one-shot-" + name)

    module = "nanolab.plans.one_shot_" + name
    monkeypatch.setattr(module + ".build_one_shot_" + name + "_plan", build)
    monkeypatch.setattr(
        "nanolab.plans.dispatch.default_tool_paths",
        lambda: SimpleNamespace(nanofaas_root=tmp_path, runs_dir=tmp_path / "runs"),
    )
    workflow = build_scenario_workflow(
        cast(Any, SimpleNamespace(workflow="one-shot-" + name, one_shot=None)),
        cast(Any, object()),
        run_dir=tmp_path / "run",
    )
    assert isinstance(workflow, Workflow)
    assert calls == [{"run_dir": tmp_path / "run", "repo_root": tmp_path}]


@pytest.mark.parametrize(
    "reference", ["relative", "absolute", "omitted", "missing", "bad-sha"]
)
def test_relative_prerequisite_paths_resolve_from_scenario_not_operator_directory(
    tmp_path, monkeypatch, reference
):
    import hashlib

    preset = (
        Path(__file__).parents[2]
        / "src/nanolab/assets/presets/scenarios/one-shot-experiment.yaml"
    )
    data = yaml.safe_load(preset.read_text())
    data["oneShot"]["runtimeDistribution"] = {
        "path": "distribution.json",
        "sha256": "a" * 64,
    }
    directory = tmp_path / "scenarios"
    directory.mkdir()
    telemetry = directory / "overhead.json"
    telemetry.write_text('{"offline":"telemetry"}')
    content = telemetry.read_bytes()
    if reference != "omitted":
        data["oneShot"].setdefault("observability", {})["vmResourceOverhead"] = {
            "path": str(telemetry) if reference == "absolute" else "overhead.json",
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        if reference == "missing":
            telemetry.unlink()
        elif reference == "bad-sha":
            telemetry.write_text("tampered")
    path = directory / "comparison.yaml"
    path.write_text(yaml.safe_dump(data))
    for cwd in (directory, tmp_path):
        monkeypatch.chdir(cwd)
        config = load_scenario(path)
        assert config.one_shot is not None
        for name in ["profile", "qualification", "runtime_distribution"]:
            artifact = getattr(config.one_shot, name)
            assert artifact.path.is_absolute() and artifact.path.parent == directory
        artifact = config.one_shot.observability.vm_resource_overhead
        if reference == "omitted":
            assert artifact is None
        elif reference in {"missing", "bad-sha"}:
            assert artifact is not None
            with pytest.raises(
                FileNotFoundError if reference == "missing" else ValueError
            ):
                artifact.read_verified()
        else:
            assert artifact is not None
            assert artifact.read_verified() == content


def test_public_cli_does_not_provision_legacy_stack_before_one_shot_preflight(
    monkeypatch,
):
    from nanolab.application.provisioning import provisioning_context

    def forbidden(*args, **kwargs):
        pytest.fail("one-shot must acquire only its run-owned topology after preflight")

    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment", forbidden
    )
    context = provisioning_context(
        cast(Any, SimpleNamespace(workflow="one-shot-experiment", backend="container")),
        cast(Any, SimpleNamespace(provider="multipass")),
        cast(Any, SimpleNamespace(nanofaas_root=Path("/unused"))),
        False,
    )
    with context:
        pass


@pytest.mark.parametrize("report_fails", [False, True])
def test_public_cli_load_failure_still_reports_and_preserves_original_error(
    tmp_path, monkeypatch, capsys, report_fails
):
    from unittest.mock import MagicMock

    preset = (
        Path(__file__).parents[2]
        / "src/nanolab/assets/presets/scenarios/one-shot-experiment.yaml"
    )
    scenario = load_scenario(preset)
    calls = []
    monkeypatch.setattr(runner_module, "require_supported_runtimes", lambda *args: None)
    monkeypatch.setattr(runner_module, "require_recipe_environment", lambda *args: None)
    monkeypatch.setattr(
        runner_module,
        "_build_run_workflow",
        lambda **kwargs: SimpleNamespace(keep=False),
    )
    monkeypatch.setattr(runner_module, "scenario_observers", lambda *args: ())

    def fail_load(*args, **kwargs):
        raise RuntimeError("load aborted")

    def report(path, *, workflow_completed):
        assert workflow_completed is False
        calls.append(path)
        if report_fails:
            raise ValueError("invalid report data")

    monkeypatch.setattr(runner_module, "_run_selected_workflow", fail_load)
    monkeypatch.setattr("nanolab.one_shot.report.render_campaign", report)
    with pytest.raises(RuntimeError, match="load aborted"):
        runner_module.execute_workflow(
            sink=MagicMock(),
            scenario_config=scenario,
            environment_config=cast(Any, object()),
            paths=cast(Any, SimpleNamespace(nanofaas_root=tmp_path)),
            keep=False,
            control_plane_url=None,
            prometheus_url=None,
            effective_run_dir=tmp_path / "run",
            only=None,
            start=None,
            until=None,
            scenario=preset,
            release_request=None,
            release_provider=None,
            release_journal=None,
            resume=False,
            provision=False,
        )
    assert calls == [tmp_path / "run"]
    if report_fails:
        assert "one-shot report unavailable" in capsys.readouterr().err


def test_catalogue_classifies_one_shot_as_multipass_not_local_container(tmp_path):
    from nanolab.cli.catalogue import workflow_catalog

    (tmp_path / "one-shot.yaml").write_text(
        "workflow: one-shot-experiment\nbackend: container\n"
    )
    assert workflow_catalog(tmp_path)["one-shot-experiment"] == (
        ("one-shot.yaml", ("multipass",)),
    )


@pytest.mark.parametrize("explicit_defaults", [False, True])
def test_public_one_shot_builder_selects_recipe_images(
    tmp_path, monkeypatch, explicit_defaults
):
    """Public one shot builder selects recipe images."""
    import nanolab.plans.one_shot_common as common
    from nanolab.config import EnvironmentConfig, ScenarioConfig

    preset = (
        Path(__file__).parents[2]
        / "src/nanolab/assets/presets/scenarios"
        / "one-shot-calibration.yaml"
    )
    data = yaml.safe_load(preset.read_text())
    if explicit_defaults:
        data.update(controlPlaneImage=None, functionImages={})
    config = ScenarioConfig.model_validate(data)
    environment = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )
    (tmp_path / "functions/rust/one-shot-workload").mkdir(parents=True)
    requests = []
    add = common.add_platform
    recipe_run = common.recipe_run_resource
    recipes = []

    def capture_recipe(**kwargs):
        recipes.append(Path(kwargs["recipe"]).name)
        return recipe_run(**kwargs)

    def capture(workflow, request, **kwargs):
        requests.append(request)
        return add(workflow, request, **kwargs)

    monkeypatch.setattr(
        "nanolab.plans.dispatch.default_tool_paths",
        lambda: SimpleNamespace(nanofaas_root=tmp_path),
    )
    monkeypatch.setattr(common, "add_platform", capture)
    monkeypatch.setattr(common, "recipe_run_resource", capture_recipe)
    compiled = build_scenario_workflow(
        config, environment, run_dir=tmp_path / "run"
    ).compile()
    assert compiled.tasks and requests
    assert recipes == ["one-shot-jvm.yaml"]
    for request in requests:
        assert request.recipe is not None
        assert request.recipe.functions == {
            "one-shot-workload": ("one-shot-workload", "rust")
        }
        assert all(
            function.image == "resolved-from-recipe" for function in request.functions
        )


def test_generic_comparison_keeps_supported_image_override():
    """Generic comparison keeps supported image override."""
    from nanolab.config import ScenarioConfig
    from nanolab.plans.runtime_comparison import _variant_image

    config = ScenarioConfig.model_validate(
        {
            "workflow": "loadtest",
            "backend": "container",
            "functions": ["word-stats-java"],
            "controlPlaneImage": "registry/control-plane:chosen",
            "functionImages": {"word-stats-java": "registry/function:chosen"},
        }
    )
    assert _variant_image(config) == "registry/control-plane:chosen"
    assert config.function_images == {"word-stats-java": "registry/function:chosen"}


def test_per_architecture_images_and_campaign_protocol_resolve_beside_the_scenario(
    tmp_path, monkeypatch
):
    preset = (
        Path(__file__).parents[2]
        / "src/nanolab/assets/presets/scenarios/one-shot-heterogeneous-pilot.yaml"
    )
    data = yaml.safe_load(preset.read_text())
    images = data["oneShot"].pop("runtimeDistribution")
    data["oneShot"]["runtimeDistributions"] = {
        "arm64": dict(images, path="arm64.json"),
        "amd64": dict(images, path="amd64.json"),
    }
    directory = tmp_path / "scenarios"
    directory.mkdir()
    path = directory / "pilot.yaml"
    path.write_text(yaml.safe_dump(data))
    monkeypatch.chdir(tmp_path)
    settings = load_scenario(path).one_shot
    assert settings is not None and settings.experiment is not None
    assert settings.runtime_distributions is not None
    assert {
        arch: artifact.path for arch, artifact in settings.runtime_distributions.items()
    } == {"arm64": directory / "arm64.json", "amd64": directory / "amd64.json"}
    protocol = settings.experiment.campaign_protocol
    assert protocol is not None and protocol.path == directory / "protocol.json"


def _run_one_shot(tmp_path, monkeypatch, *flags, fails=False):
    """Run the public CLI on the experiment preset without --run-dir."""
    import typer
    from typer.testing import CliRunner

    import nanolab.cli.product as product
    import nanolab.plans.dispatch as dispatch

    paths = ToolPaths.from_roots(tmp_path, tmp_path, workspace_root=tmp_path)
    seen: dict[str, list[Path]] = {"built": [], "reported": []}

    def build(_config, _environment, *, run_dir, repo_root):
        seen["built"].append(run_dir)
        return Workflow("one-shot")

    def run(*_args, **_kwargs):
        if fails:
            raise RuntimeError("load aborted")

    def report(path, *, workflow_completed):
        assert workflow_completed is not fails
        seen["reported"].append(path)

    monkeypatch.setattr(product, "default_tool_paths", lambda: paths)
    monkeypatch.setattr(dispatch, "default_tool_paths", lambda: paths)
    monkeypatch.setattr(
        "nanolab.plans.one_shot_experiment.build_one_shot_experiment_plan", build
    )
    monkeypatch.setattr(runner_module, "_run_selected_workflow", run)
    monkeypatch.setattr(runner_module, "scenario_observers", lambda *args: ())
    monkeypatch.setattr("nanolab.one_shot.report.render_campaign", report)
    # One-shot provisions its own nodes; nothing here may launch a VM.
    monkeypatch.setattr(runner_module, "provisioning_context", lambda *a: nullcontext())
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(
        app,
        ["run", "one-shot-experiment.yaml", "--environment", "multipass.yaml", *flags],
    )
    return result, seen


@pytest.mark.parametrize("fails", [False, True])
def test_a_one_shot_run_without_run_dir_reports_in_its_own_directory(
    tmp_path, monkeypatch, fails
):
    result, seen = _run_one_shot(tmp_path, monkeypatch, fails=fails)
    assert result.exit_code == (1 if fails else 0), result.output
    [directory] = seen["built"]
    assert directory.parent == tmp_path / "runs"
    assert seen["reported"] == [directory]
    metadata = json.loads((directory / "run-metadata.json").read_text())
    assert metadata["status"] == ("failed" if fails else "passed")


def test_one_shot_refuses_keep_it_cannot_release(tmp_path, monkeypatch):
    result, seen = _run_one_shot(tmp_path, monkeypatch, "--keep")
    assert result.exit_code == 2
    assert "--keep" in result.output and seen["built"] == []


def _plan(tmp_path, monkeypatch, scenario, *flags):
    """Plan through the public CLI with host probes and commands refused."""
    import gc
    import subprocess
    import tempfile

    import typer
    from typer.testing import CliRunner

    import nanolab.cli.product as product

    def refuse(*_args, **_kwargs):
        raise AssertionError("a plan must not probe the host or run commands")

    workspace, scratch = tmp_path / "workspace", tmp_path / "scratch"
    workspace.mkdir()
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    monkeypatch.setenv("NANOLAB_WORKSPACE", str(workspace))
    monkeypatch.chdir(workspace)
    monkeypatch.setattr("nanolab.one_shot.infrastructure.host_capacity", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(
        app, ["plan", scenario, "--environment", "multipass.yaml", *flags]
    )
    gc.collect()  # the plan's scratch lives exactly as long as its workflow
    assert list(scratch.iterdir()) == []
    return result, workspace


@pytest.mark.nanofaas
@pytest.mark.parametrize("explicit", [False, True])
def test_a_one_shot_plan_compiles_offline_and_leaves_no_run_files(
    tmp_path, monkeypatch, explicit
):
    flags = ("--run-dir", str(tmp_path / "chosen")) if explicit else ()
    result, workspace = _plan(
        tmp_path, monkeypatch, "one-shot-calibration.yaml", *flags
    )
    assert result.exit_code == 0, result.output + repr(result.exception)
    assert list(workspace.iterdir()) == []
    assert not (tmp_path / "chosen").exists()


@pytest.mark.nanofaas
def test_a_qualified_one_shot_plan_names_its_missing_input(tmp_path, monkeypatch):
    # Keep Rich from splitting the filename across the borders of the error panel.
    monkeypatch.setenv("COLUMNS", "180")
    result, _workspace = _plan(tmp_path, monkeypatch, "one-shot-experiment.yaml")
    assert result.exit_code == 2, repr(result.exception)
    assert "input artifact not found" in result.output
    assert "profile.json" in result.output
