import json

import pytest
from typer.testing import CliRunner

import nanolab.cli.product as product
import nanolab.runner as runner_module
from nanolab.app.main import app
from nanolab.tasks.resource_tasks import resource_of


@pytest.mark.parametrize(
    ("command", "options"),
    [
        ("run", ["--keep"]),
        ("run", ["--resume"]),
        ("run", ["--teardown"]),
        ("run", ["--only", "x"]),
        ("plan", ["--from", "x"]),
        ("plan", ["--until", "x"]),
        ("run", ["--control-plane-url", "http://localhost:1"]),
        ("plan", ["--prometheus-url", "http://localhost:2"]),
    ],
)
def test_forbidden_options_rejected_before_acquisition(
    tmp_path, monkeypatch, command, options
):
    scenario = tmp_path / "contract.yaml"
    scenario.write_text(
        "workflow: contract\nbackend: container\n"
        "functions: [word-stats]\ncontract: {}\n"
    )

    def unexpected(*args, **kwargs):
        pytest.fail("forbidden options reached platform acquisition")

    monkeypatch.setattr(runner_module, "provisioning_context", unexpected)
    monkeypatch.setattr(runner_module, "build_scenario_workflow", unexpected)
    monkeypatch.setattr(product, "_run_teardown", unexpected)
    result = CliRunner().invoke(app, [command, str(scenario), *options])
    assert result.exit_code == 2, result.output
    assert "contract" in result.output.lower()


@pytest.mark.parametrize(
    "name", ["artifact-contract-container", "artifact-contract-smoke-container"]
)
def test_installed_contract_preset_resolution(name):
    from nanolab.application.inputs import load_scenario
    from nanolab.workspace.paths import discover_tool_root

    config = load_scenario(discover_tool_root() / "scenarios" / f"{name}.yaml")
    assert config.workflow == "contract"
    assert config.contract is not None
    assert config.backend == "container"


@pytest.mark.parametrize("failure", [False, "release", "task"])
def test_contract_skips_control_plane_provisioning_and_finalizes_after_release(
    tmp_path, monkeypatch, failure
):
    from sonata_engine import Task, TaskInputs, TaskOutcome, Workflow

    from nanolab.workspace.paths import ToolPaths, discover_tool_root

    run_dir = tmp_path / "run"
    scenario = tmp_path / "scenario.yaml"
    scenario.write_text(
        "workflow: contract\nbackend: container\n"
        "functions: [word-stats]\ncontract: {}\n"
    )
    source = tmp_path / "source"
    source.mkdir()
    (source / "build.gradle").write_text("version = '1.0.0'\n")
    monkeypatch.setattr(
        product,
        "default_tool_paths",
        lambda: ToolPaths.from_roots(
            source, discover_tool_root(), workspace_root=tmp_path
        ),
    )
    events = []

    def release(inputs, value):
        events.append("released")
        if failure == "release":
            raise RuntimeError("release failed")

    resource = resource_of("owned test resource", lambda inputs: None, release)

    class Invoke(Task[None]):
        title = "Invoke packaged contracts"

        def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
            events.append("cases")
            if failure == "task":
                raise RuntimeError("measurement failed")
            return TaskOutcome()

    workflow = Workflow(workflow_id="contract-test")
    workflow.add(Invoke(), requires=(resource,))

    def build(*args, **kwargs):
        assert kwargs["scenario_path"] == scenario
        return workflow

    def unexpected(*args, **kwargs):
        pytest.fail("contract reached control-plane provisioning")

    def finalize(root, *, executor):
        # This test covers product/engine lifecycle; finalizer integrity has real
        # filesystem/Docker-boundary coverage in tests/plans/test_contract.py.
        assert events == ["cases", "released"]
        events.append("qualified")
        root.mkdir(parents=True, exist_ok=True)
        marker = root / "qualification.json"
        marker.write_text("{}")
        return marker

    import nanolab.plans.contract as contract

    monkeypatch.setattr(runner_module, "build_scenario_workflow", build)
    monkeypatch.setattr(runner_module, "provisioning_context", unexpected)
    monkeypatch.setattr(contract, "finalize_contract_run", finalize)
    result = CliRunner().invoke(app, ["run", str(scenario), "--run-dir", str(run_dir)])
    assert result.exit_code == (1 if failure else 0), result.output
    assert (run_dir / "qualification.json").exists() == (not failure)
    journal = run_dir / "workflow.jsonl"
    previous = journal.read_bytes()
    assert previous
    assert events == (
        ["cases", "released"] if failure else ["cases", "released", "qualified"]
    )

    args = ["run", str(scenario), "--run-dir", str(run_dir), "--resume"]
    events.clear()
    if failure == "task":
        failure = False
        # Reject truncated evidence, changed inputs and retention before acquisition.
        journal.write_bytes(previous + b"{")
        assert CliRunner().invoke(app, args).exit_code == 2
        journal.write_bytes(previous + b'{"kind":"retained"}\n')
        assert CliRunner().invoke(app, args).exit_code == 2
        journal.write_bytes(previous)
        original = scenario.read_text()
        scenario.write_text(original.replace("word-stats", "json-transform"))
        assert CliRunner().invoke(app, args).exit_code == 2
        scenario.write_text(original)
        assert events == []
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, result.output
        assert events == ["cases", "released", "qualified"]
        (attempt,) = tmp_path.glob("run-retry-*")
        assert (attempt / "qualification.json").exists()
        assert (attempt / "workflow.jsonl").read_bytes() != previous
        assert (
            json.loads((run_dir / "run-metadata.json").read_text())["status"]
            == "failed"
        )
    else:
        assert CliRunner().invoke(app, args).exit_code == 2
        assert events == []
    assert journal.read_bytes() == previous


def test_remote_provider_rejected_before_acquisition(tmp_path, monkeypatch):
    scenario = tmp_path / "scenario.yaml"
    scenario.write_text(
        "workflow: contract\nbackend: container\n"
        "functions: [word-stats]\ncontract: {}\n"
    )
    environment = tmp_path / "environment.yaml"
    environment.write_text(
        "provider: external\nroles:\n  stack: {host: example.invalid}\n"
    )

    def unexpected(*args, **kwargs):
        pytest.fail("remote provider reached platform")

    monkeypatch.setattr(runner_module, "build_scenario_workflow", unexpected)
    result = CliRunner().invoke(
        app, ["plan", str(scenario), "--environment", str(environment)]
    )
    assert result.exit_code == 2, result.output
    assert "local" in result.output
