import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import yaml
from sonata_engine import Workflow

from edgelab.commands import run as command
from edgelab.config.inputs import load_scenario
from edgelab.plans import build_workflow
from tests.catalog_fixture import make_function

pytestmark = pytest.mark.usefixtures("simulated_one_shot_host")


@pytest.mark.parametrize("name", ["calibration", "qualification", "experiment"])
def test_cli_routes_one_shot_to_dedicated_builder_with_run_directory(
    tmp_path, monkeypatch, name
):
    calls = []

    def build(config, environment, **kwargs):
        calls.append(kwargs)
        return Workflow("one-shot-" + name)

    module = "edgelab.plans." + name
    monkeypatch.setattr(module + ".build_one_shot_" + name + "_plan", build)
    monkeypatch.setattr(
        "edgelab.plans.fingerprint_document", lambda: {"development": False}
    )
    workflow = build_workflow(
        cast(Any, SimpleNamespace(workflow="one-shot-" + name, one_shot=None)),
        cast(Any, object()),
        root=tmp_path,
        run_dir=tmp_path / "run",
        supervision=(supervision := cast(Any, object())),
    )
    assert isinstance(workflow, Workflow)
    assert calls == [
        {
            "run_dir": tmp_path / "run",
            "repo_root": tmp_path,
            "supervision": supervision,
        }
    ]


@pytest.mark.parametrize(
    "reference", ["relative", "absolute", "omitted", "missing", "bad-sha"]
)
def test_relative_prerequisite_paths_resolve_from_scenario_not_operator_directory(
    tmp_path, monkeypatch, reference
):
    import hashlib

    preset = (
        Path(__file__).parents[2]
        / "src/edgelab/assets/presets/scenarios/one-shot-experiment.yaml"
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


@pytest.mark.parametrize("explicit_defaults", [False, True])
def test_public_one_shot_builder_selects_recipe_images(
    tmp_path, monkeypatch, explicit_defaults
):
    """Public one shot builder selects recipe images."""
    import edgelab.plans.common as common
    from edgelab.config import OneShotEnvironment, OneShotScenario

    preset = (
        Path(__file__).parents[2]
        / "src/edgelab/assets/presets/scenarios"
        / "one-shot-calibration.yaml"
    )
    data = yaml.safe_load(preset.read_text())
    if explicit_defaults:
        data.update(controlPlaneImage=None, functionImages={})
    config = OneShotScenario.model_validate(data)
    environment = OneShotEnvironment.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )
    make_function(tmp_path, "one-shot-workload", "rust")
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

    monkeypatch.setattr(common, "add_platform", capture)
    monkeypatch.setattr(common, "recipe_run_resource", capture_recipe)
    compiled = build_workflow(
        config, environment, root=tmp_path, run_dir=tmp_path / "run"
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


def test_per_architecture_images_and_campaign_protocol_resolve_beside_the_scenario(
    tmp_path, monkeypatch
):
    preset = (
        Path(__file__).parents[2]
        / "src/edgelab/assets/presets/scenarios/one-shot-heterogeneous-pilot.yaml"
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


LOCAL_MACHINES = "multipass-one-shot.yaml.example"


def _run_experiment(tmp_path, monkeypatch, *flags, fails=False, report_fails=False):
    """Run the experiment preset; nothing is built or acquired."""
    seen: dict[str, list[Path]] = {"built": [], "reported": []}

    def build(_config, _environment, *, run_dir, repo_root, supervision):
        assert supervision is not None
        seen["built"].append(run_dir)
        return Workflow("one-shot")

    def run(*_args, **_kwargs):
        if fails:
            raise RuntimeError("load aborted")

    def report(path, *, workflow_completed):
        assert workflow_completed is not fails
        seen["reported"].append(path)
        if report_fails:
            raise ValueError("invalid report data")

    monkeypatch.setenv("NANOLAB_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(
        command,
        "default_tool_paths",
        lambda: SimpleNamespace(nanofaas_root=tmp_path, runs_dir=tmp_path / "runs"),
    )
    monkeypatch.setattr(
        "edgelab.plans.experiment.build_one_shot_experiment_plan", build
    )
    monkeypatch.setattr(Workflow, "run", run)
    monkeypatch.setattr(command, "render_campaign", report)
    arguments = ["one-shot-experiment.yaml", "--environment", LOCAL_MACHINES, *flags]
    if fails:
        with pytest.raises(RuntimeError, match="load aborted"):
            command.run(arguments)
    else:
        command.run(arguments)
    return seen


@pytest.mark.parametrize("report_fails", [False, True])
@pytest.mark.parametrize("fails", [False, True])
def test_a_run_reports_in_its_own_directory_and_keeps_its_own_error(
    tmp_path, monkeypatch, capsys, fails, report_fails
):
    seen = _run_experiment(
        tmp_path, monkeypatch, fails=fails, report_fails=report_fails
    )
    [directory] = seen["built"]
    assert directory.parent == tmp_path / "runs"
    assert seen["reported"] == [directory]
    metadata = json.loads((directory / "run-metadata.json").read_text())
    assert metadata["status"] == ("failed" if fails else "passed")
    assert metadata["error"] == ("load aborted" if fails else None)
    unavailable = "one-shot report unavailable" in capsys.readouterr().err
    assert unavailable is report_fails


@pytest.mark.parametrize(
    ("flags", "reason"),
    [
        (["--environment", LOCAL_MACHINES, "--keep"], "--keep"),
        ([], "requires a multipass environment, not local"),
    ],
)
def test_a_run_refuses_what_it_cannot_do_before_building(
    tmp_path, monkeypatch, capsys, flags, reason
):
    monkeypatch.setenv("NANOFAAS_ROOT", str(tmp_path))
    for marker in ("build.gradle", "settings.gradle"):
        (tmp_path / marker).touch()
    monkeypatch.setattr(
        command, "build_workflow", lambda *_a, **_k: pytest.fail("nothing may be built")
    )
    with pytest.raises(SystemExit) as refused:
        command.run(["one-shot-calibration.yaml", *flags])
    assert refused.value.code == 2
    assert reason in capsys.readouterr().err


def test_a_run_never_writes_over_the_journal_of_another(tmp_path, monkeypatch, capsys):
    (tmp_path / "workflow.jsonl").write_text("kept")
    with pytest.raises(SystemExit):
        _run_experiment(tmp_path, monkeypatch, "--run-dir", str(tmp_path))
    assert "fresh --run-dir" in capsys.readouterr().err
    assert (tmp_path / "workflow.jsonl").read_text() == "kept"


def _plan(tmp_path, monkeypatch, scenario, *flags):
    """Plan with host probes and commands refused."""
    import gc
    import subprocess
    import tempfile

    def refuse(*_args, **_kwargs):
        raise AssertionError("a plan must not probe the host or run commands")

    workspace, scratch = tmp_path / "workspace", tmp_path / "scratch"
    workspace.mkdir()
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    monkeypatch.setenv("NANOLAB_WORKSPACE", str(workspace))
    monkeypatch.chdir(workspace)
    monkeypatch.setattr("edgelab.one_shot.infrastructure.host_capacity", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    try:
        command.plan([scenario, "--environment", LOCAL_MACHINES, *flags])
    finally:
        gc.collect()  # the plan's scratch lives exactly as long as its workflow
        left = list(scratch.iterdir()), list(workspace.iterdir())
    assert left == ([], [])


@pytest.mark.parametrize("explicit", [False, True])
def test_a_plan_compiles_offline_and_leaves_no_files(
    tmp_path, monkeypatch, capsys, nanofaas_root, explicit
):
    flags = ("--run-dir", str(tmp_path / "chosen")) if explicit else ()
    _plan(tmp_path, monkeypatch, "one-shot-calibration.yaml", *flags)
    assert "Independent one-shot service calibration" in capsys.readouterr().out
    assert not (tmp_path / "chosen").exists()


def test_a_plan_names_its_missing_input(tmp_path, monkeypatch, capsys, nanofaas_root):
    with pytest.raises(SystemExit) as refused:
        _plan(tmp_path, monkeypatch, "one-shot-experiment.yaml")
    assert refused.value.code == 2
    error = capsys.readouterr().err
    assert "input artifact not found" in error and "profile.json" in error
