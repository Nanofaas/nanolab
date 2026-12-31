import json
import subprocess
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock

import pytest
from sonata_engine import Selection, Task, TaskInputs, TaskOutcome
from sonata_engine import Workflow as SonataWorkflow
from typer.testing import CliRunner

import nanolab.cli.product as product_module
import nanolab.runner as runner_module
from nanolab.app.main import app
from nanolab.application.run_options import refuse_foreign_server
from nanolab.config.scenario import ScenarioConfig
from nanolab.workspace.paths import ToolPaths, discover_tool_root
from nanolab.workspace.provenance import git_provenance

# These tests pass repo-relative paths (scenarios/..., environments/...) to the
# CLI, so they must run from the project root regardless of pytest's cwd.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("command", ["plan", "run"])
@pytest.mark.parametrize("checkout", ["rust", "empty", "platform"])
def test_invalid_source_checkout_stops_before_preparation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, checkout: str
) -> None:
    if checkout == "rust":
        for marker in ("Cargo.toml", "build.gradle", "settings.gradle.kts"):
            (tmp_path / marker).touch()
    elif checkout == "platform":
        for marker in ("build.gradle", "settings.gradle", "bom.yaml"):
            (tmp_path / marker).touch()
        (tmp_path / "recipes").mkdir()
        (tmp_path / "recipes/cli-contract-java.yaml").touch()
    monkeypatch.setenv("NANOFAAS_ROOT", str(tmp_path))

    def unexpected(*args, **kwargs):
        pytest.fail("Invalid checkout must fail before workflow preparation")

    monkeypatch.setattr(product_module, "run_and_record", unexpected)
    monkeypatch.setattr(product_module, "build_scenario_workflow", unexpected)
    result = CliRunner().invoke(
        app, [command, "cli-contract-container.yaml", "--environment", "local.yaml"]
    )
    assert result.exit_code == 2, result.exception
    assert "NANOFAAS_ROOT" in result.output
    assert "--distribution" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("option", ["--resume", "--keep", "--teardown"])
def test_multiarch_rejects_incomplete_cleanup_or_resume_before_provisioning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, option: str
) -> None:
    from tests.plans.test_recipe_validate import multiarch_profile

    profile = multiarch_profile(tmp_path)
    scenario = tmp_path / "scenario.yaml"
    scenario.write_text(
        "workflow: validate\nbackend: container\nfunctions: [word-stats-java]\n"
        f"recipeProfile: {profile}\n"
    )

    def unexpected(*args, **kwargs):
        pytest.fail("Must reject unsupported selection before provisioning")

    monkeypatch.setattr(runner_module, "provisioning_context", unexpected)
    monkeypatch.setattr(product_module, "_run_teardown", unexpected)
    result = CliRunner().invoke(app, ["run", str(scenario), option])
    assert result.exit_code == 2
    assert "unsupported" in result.output or "supported" in result.output


@pytest.fixture(autouse=True)
def _run_from_project_root(monkeypatch):
    monkeypatch.chdir(_PROJECT_ROOT)


def _sonata_workflow(*, fails: str | None = None) -> SonataWorkflow:
    """Build a real one-task Sonata workflow for the CLI scenarios.

    A real workflow rather than a fake: the CLI calls compile() and run(select=)
    on these, and a stand-in that only grew those two methods would prove less
    than the engine itself does.
    """

    class _One(Task[None]):
        title = "Test task"

        def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
            del inputs
            if fails is not None:
                raise RuntimeError(fails)
            return TaskOutcome()

    workflow = SonataWorkflow(workflow_id="test")
    workflow.add(_One())
    return workflow


def test_top_level_exposes_only_the_intended_product_commands() -> None:
    """The surface is a deliberate list, not whatever happens to be registered.

    `compare` earns its place by being the one thing `run` cannot express: it
    holds one cluster across many runs and varies the control-plane build between
    them, where `run` compiles a single scenario once. `compare-report` recomputes
    experiment-02 aggregates from saved evidence without provisioning.
    """
    result = CliRunner().invoke(app, ["--help"])

    assert result.exit_code == 0
    commands = {command.name for command in app.registered_commands}
    assert commands == {
        "run",
        "plan",
        "list",
        "conformance",
        "workflows",
        "inspect",
        "doctor",
        "tui",
        "compare",
        "compare-report",
        "soak-evaluate",
    }


@pytest.mark.parametrize("workflow", ["validate", "loadtest", "cli"])
def test_recipe_workflows_get_unique_default_run_directory(
    tmp_path: Path, workflow: str
) -> None:
    first = runner_module.default_run_dir(None, workflow, tmp_path, recipe=True)
    second = runner_module.default_run_dir(None, workflow, tmp_path, recipe=True)

    assert first is not None and second is not None
    assert first != second
    assert first.parent == second.parent == tmp_path
    assert first.name.startswith("recipe-")
    plain = runner_module.default_run_dir(None, workflow, tmp_path)
    if workflow == "loadtest":
        assert plain is not None and plain.name.startswith("loadtest-")
    else:
        assert plain is None


@pytest.mark.nanofaas
@pytest.mark.parametrize("command", ["plan", "run"])
def test_recipe_cli_uses_its_owned_endpoint_at_product_entry(
    command, tmp_path, monkeypatch
):

    scenario = product_module.load_scenario(Path("cli-contract-k8s-native-parity.yaml"))
    refuse_foreign_server(scenario, None)
    monkeypatch.setattr(
        "nanolab.plans.dispatch.build_cli_plan",
        lambda *args, **kwargs: _sonata_workflow(),
    )
    result = CliRunner().invoke(
        app,
        [
            command,
            "cli-contract-k8s-native-parity.yaml",
            "--run-dir",
            str(tmp_path / "run"),
        ],
    )
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("backend", ["container", "containerd", "k8s"])
def test_a_cli_run_refuses_a_server_it_did_not_start(backend: str) -> None:
    """Nothing identifies a foreign server's version, language or modules."""
    config = ScenarioConfig.model_validate(
        {"workflow": "cli", "functions": ["word-stats-java"], "backend": backend}
    )
    refuse_foreign_server(config, None)

    with pytest.raises(ValueError, match="starts its own server"):
        refuse_foreign_server(config, "http://127.0.0.1:18080")


@pytest.mark.nanofaas
@pytest.mark.parametrize("command", ["plan", "run"])
def test_a_cli_command_refuses_a_server_it_did_not_start(command: str) -> None:
    result = CliRunner().invoke(
        app,
        [command, "cli-contract-container.yaml", "--control-plane-url", "http://x"],
    )

    assert result.exit_code == 2, result.output
    assert "starts its own server" in " ".join(result.output.replace("│", " ").split())


def test_list_does_not_require_nanofaas_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NANOFAAS_ROOT", raising=False)

    result = CliRunner().invoke(app, ["list"])

    assert result.exit_code == 0, result.output
    assert "deployment-lifecycle-container.yaml" in result.output


def test_workflows_lists_supported_environment_providers() -> None:
    result = CliRunner().invoke(app, ["workflows"])

    assert result.exit_code == 0, result.output
    assert "validate" in result.output
    assert "local, multipass, external, azure, proxmox" in result.output
    assert "release" in result.output
    assert "azure" in result.output


def test_workflow_lists_scenarios_in_a_formatted_table() -> None:
    result = CliRunner().invoke(app, ["workflows"])

    assert result.exit_code == 0, result.output
    assert "Workflow" in result.output
    assert "Scenarios" in result.output
    assert "autoscaling-cycle-container.yaml" in result.output


def test_workflows_discovers_added_and_removed_scenarios(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    scenario = scenarios / "temporary.yaml"
    scenario.write_text("workflow: temporary\nbackend: k8s\n", encoding="utf-8")
    monkeypatch.setattr(product_module, "discover_tool_root", lambda: tmp_path)

    result = CliRunner().invoke(app, ["workflows"])
    assert "temporary" in result.output
    assert "local, multipass, external, azure, proxmox" in result.output

    scenario.unlink()
    result = CliRunner().invoke(app, ["workflows"])
    assert "temporary:" not in result.output


def test_doctor_uses_shared_diagnostics(monkeypatch) -> None:
    shared_check = MagicMock(return_value=["docker"])
    monkeypatch.setattr(
        product_module,
        "diagnostics",
        SimpleNamespace(missing_executables=shared_check),
        raising=False,
    )
    monkeypatch.setattr(
        product_module,
        "shutil",
        SimpleNamespace(
            which=lambda _name: (_ for _ in ()).throw(
                AssertionError("CLI duplicated the executable check")
            )
        ),
        raising=False,
    )

    result = CliRunner().invoke(app, ["doctor"])

    assert result.exit_code != 0
    assert "missing executables: docker" in result.output
    shared_check.assert_called_once_with()


@pytest.mark.nanofaas
def test_plan_builds_shared_validate_workflow() -> None:
    result = CliRunner().invoke(
        app,
        [
            "plan",
            "deployment-lifecycle-k8s.yaml",
            "--environment",
            "local.yaml",
        ],
    )

    assert result.exit_code == 0
    assert "assemble-staged-recipe" in result.stdout
    assert "load-recipe-images-into-selected-minikube" in result.stdout
    assert "forward-recipe-api-from-minikube-to-host-loopback" in result.stdout
    assert "run-kubernetes-e2e-test" not in result.stdout
    assert "inspect-resources-of-fn-word-stats-java" in result.stdout


@pytest.mark.nanofaas
def test_run_renders_normalized_task_progress(monkeypatch) -> None:
    monkeypatch.setattr(
        "nanolab.runner.build_scenario_workflow",
        lambda *args, **kwargs: _sonata_workflow(),
    )

    result = CliRunner().invoke(app, ["run", "autoscaling-cycle-k8s.yaml"])

    assert result.exit_code == 0
    # The compiler owns the id, so progress lines carry NNN.slug.
    assert "[001.test-task] running" in result.stdout
    assert "[001.test-task] passed" in result.stdout


def test_run_container_loadtest_requires_k6_before_building_the_workflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    build = MagicMock(side_effect=AssertionError("workflow must not be built"))
    monkeypatch.setattr(runner_module, "build_scenario_workflow", build)
    monkeypatch.setattr(
        runner_module,
        "missing_executables",
        lambda required=(): ["k6"] if required == ("k6",) else [],
    )

    result = CliRunner().invoke(app, ["run", "autoscaling-cycle-container.yaml"])

    assert result.exit_code != 0
    assert "requires k6 on the host" in result.output
    build.assert_not_called()


@pytest.mark.parametrize("command", ["plan", "run"])
def test_archived_release_guides_users_before_provisioning(command, monkeypatch):
    provision = MagicMock(side_effect=AssertionError("must not provision"))
    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment", provision
    )
    result = CliRunner().invoke(app, [command, "release.yaml"])
    assert result.exit_code == 2, result.exception
    assert "nanolab release plan" in result.output
    assert "nanolab release run" in result.output
    provision.assert_not_called()


def test_generic_run_help_omits_retired_options() -> None:
    result = CliRunner().invoke(app, ["run", "--help"])

    assert result.exit_code == 0, result.output
    assert "--resume" in result.output
    assert "--release-config" not in result.output


def test_generic_run_rejects_resume_without_previous_journal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    build = MagicMock()
    monkeypatch.setattr(runner_module, "build_scenario_workflow", build)

    result = CliRunner().invoke(
        app,
        ["run", "autoscaling-cycle-k8s.yaml", "--resume"],
    )

    assert result.exit_code != 0
    assert "--resume requires --run-dir" in result.output
    assert "Traceback" not in result.output
    build.assert_not_called()


@pytest.mark.parametrize("url", [[], ["--control-plane-url", "http://cp.example"]])
def test_run_refuses_k8s_cli_on_a_local_cluster_without_a_recipe(
    monkeypatch: pytest.MonkeyPatch, url: list[str]
) -> None:
    build = MagicMock()
    monkeypatch.setattr(runner_module, "build_scenario_workflow", build)

    result = CliRunner().invoke(app, ["run", "cli-contract-k8s.yaml", *url])

    assert result.exit_code != 0
    assert "k8s cli runs on multipass" in result.output
    assert "Traceback" not in result.output
    build.assert_not_called()


@pytest.mark.nanofaas
def test_cli_resumes_from_the_explicit_run_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(
        runner_module, "build_scenario_workflow", lambda *a, **kw: _sonata_workflow()
    )
    args = ["run", "cli-contract-container.yaml", "--run-dir", str(tmp_path)]
    first = CliRunner().invoke(app, args)
    assert first.exit_code == 0, first.exception
    journal = tmp_path / "workflow.jsonl"
    before = journal.read_bytes()
    resumed = CliRunner().invoke(app, [*args, "--resume"])
    assert resumed.exit_code == 0, resumed.exception
    assert journal.read_bytes().startswith(before)
    assert journal.stat().st_size > len(before)


@pytest.mark.nanofaas
def test_run_container_cli_builds_and_runs_without_an_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = MagicMock()
    build = MagicMock(return_value=workflow)
    monkeypatch.setattr(runner_module, "build_scenario_workflow", build)

    result = CliRunner().invoke(
        app,
        ["run", "cli-contract-container.yaml"],
    )

    assert result.exit_code == 0, result.output
    assert build.call_args.kwargs["control_plane_url"] is None
    workflow.run.assert_called_once()


def test_run_container_cli_requires_local_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    build = MagicMock()
    monkeypatch.setattr(runner_module, "build_scenario_workflow", build)

    result = CliRunner().invoke(
        app,
        [
            "run",
            "cli-contract-container.yaml",
            "--environment",
            "multipass.yaml",
        ],
    )

    assert result.exit_code != 0
    assert "container cli runs on local, not" in result.output
    assert "Traceback" not in result.output
    build.assert_not_called()


def test_run_container_cli_rejects_nonlocal_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A local environment is rejected generically; using Multipass here proves
    # the container workflow rejects the non-local case on its own terms.
    build = MagicMock()
    monkeypatch.setattr(runner_module, "build_scenario_workflow", build)

    result = CliRunner().invoke(
        app,
        [
            "run",
            "cli-contract-container.yaml",
            "--environment",
            "multipass.yaml",
        ],
    )

    assert result.exit_code != 0
    assert "container cli runs on local, not" in result.output
    assert "Traceback" not in result.output
    build.assert_not_called()


def test_run_container_cli_rejects_keep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    build = MagicMock()
    monkeypatch.setattr(runner_module, "build_scenario_workflow", build)

    result = CliRunner().invoke(
        app,
        ["run", "cli-contract-container.yaml", "--keep"],
    )

    assert result.exit_code != 0
    assert "--keep is not supported for a cli container scenario" in result.output
    assert "Traceback" not in result.output
    build.assert_not_called()


@pytest.mark.nanofaas
def test_run_provisioned_k8s_cli_skips_the_legacy_provisioning_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # cli/k8s owns its own VM/Helm lifecycle inside the compiled
    # Sonata plan (see nanolab.plans.cli.build_cli_plan); it must never also
    # go through the legacy provision_environment context manager.
    workflow = MagicMock()
    build_cli_plan = MagicMock(return_value=workflow)
    monkeypatch.setattr("nanolab.plans.dispatch.build_cli_plan", build_cli_plan)

    def _legacy_provision_must_not_run(*args, **kwargs):
        raise AssertionError("legacy provision_environment must not run for cli/k8s")

    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment",
        _legacy_provision_must_not_run,
    )

    result = CliRunner().invoke(
        app,
        [
            "run",
            "cli-contract-k8s.yaml",
            "--environment",
            "multipass.yaml",
        ],
    )

    assert result.exit_code == 0, result.output
    assert build_cli_plan.call_args.kwargs["environment"].provider == "multipass"
    workflow.run.assert_called_once_with(
        select=Selection(only=None, start=None, until=None),
        observers=(),
        journal=ANY,
        resume=False,
        verifiers={},
    )


@pytest.mark.nanofaas
def test_plan_provisioned_k8s_cli_shows_the_whole_contract_workflow() -> None:
    result = CliRunner().invoke(
        app,
        [
            "plan",
            "cli-contract-k8s.yaml",
            "--environment",
            "multipass.yaml",
        ],
    )

    assert result.exit_code == 0, result.output
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 24
    assert "001.build-nanofaas-cli" in result.stdout
    assert "002.acquire-stack-vm" in result.stdout
    assert "024.release-stack-vm" in result.stdout
    assert "registry" not in result.stdout


@pytest.mark.nanofaas
def test_run_provisions_before_executing_workflow(monkeypatch, tmp_path: Path) -> None:
    actions: list[str] = []
    workflow = _sonata_workflow()

    @contextmanager
    def provision(*args, **kwargs):
        actions.append(f"provision:keep={kwargs['keep']}")
        try:
            yield
        finally:
            actions.append("cleanup")

    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment", provision
    )
    monkeypatch.setattr(
        "nanolab.runner.build_scenario_workflow",
        lambda *args, **kwargs: (
            actions.append(
                f"build:{kwargs['control_plane_url']}:{kwargs['prometheus_url']}"
            )
            or workflow
        ),
    )
    monkeypatch.setattr(
        "nanolab.application.execution.resolve_loadtest_urls",
        lambda *args, **kwargs: (
            actions.append("resolve") or "http://stack:30080",
            "http://stack:30090",
        ),
    )
    # Forwarding the Prometheus port would open a real ssh to the fake host.
    monkeypatch.setattr(
        "nanolab.application.execution.prometheus_over_ssh",
        lambda _environment, url, **_kwargs: nullcontext(url),
    )
    # Sonata's run takes `select`; the point here is the ordering of provisioning
    # around it, not what it runs.
    monkeypatch.setattr(workflow, "run", lambda **_kwargs: actions.append("run"))
    monkeypatch.setattr(
        "nanolab.runner.git_provenance",
        lambda *args: (
            actions.append("provenance")
            or {
                "git_commit": "abc",
                "git_dirty": False,
                "git_diff_sha256": "digest",
                "git_status": [],
            }
        ),
    )

    result = CliRunner().invoke(
        app,
        [
            "run",
            "autoscaling-cycle-k8s.yaml",
            "--environment",
            "multipass.yaml",
            "--run-dir",
            str(tmp_path),
        ],
    )

    assert result.exit_code == 0
    assert actions == [
        "provenance",
        "provision:keep=False",
        "resolve",
        "build:http://stack:30080:http://stack:30090",
        "run",
        "cleanup",
    ]
    metadata = json.loads((tmp_path / "run-metadata.json").read_text(encoding="utf-8"))
    assert metadata["schema_version"] == 1
    assert metadata["status"] == "passed"
    assert metadata["git_commit"]
    assert isinstance(metadata["git_dirty"], bool)
    assert metadata["git_diff_sha256"]
    assert isinstance(metadata["git_status"], list)
    assert metadata["scenario"]["config"]["workflow"] == "loadtest"
    assert metadata["environment"]["config"]["provider"] == "multipass"
    assert metadata["tasks"] == []


def test_git_provenance_fingerprints_tracked_and_untracked_content(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(("git", "init", "-q"), cwd=repo, check=True)
    subprocess.run(
        ("git", "config", "user.email", "test@example.com"), cwd=repo, check=True
    )
    subprocess.run(("git", "config", "user.name", "Test"), cwd=repo, check=True)
    tracked = repo / "tracked.txt"
    tracked.write_text("base", encoding="utf-8")
    subprocess.run(("git", "add", "tracked.txt"), cwd=repo, check=True)
    subprocess.run(("git", "commit", "-qm", "base"), cwd=repo, check=True)

    clean = git_provenance(repo)
    tracked.write_text("changed", encoding="utf-8")
    tracked_change = git_provenance(repo)
    untracked = repo / "untracked.txt"
    untracked.write_text("one", encoding="utf-8")
    untracked_one = git_provenance(repo)
    untracked.write_text("two", encoding="utf-8")
    untracked_two = git_provenance(repo)

    assert clean["git_dirty"] is False
    assert tracked_change["git_diff_sha256"] != clean["git_diff_sha256"]
    assert untracked_one["git_diff_sha256"] != tracked_change["git_diff_sha256"]
    assert untracked_two["git_diff_sha256"] != untracked_one["git_diff_sha256"]


@pytest.mark.nanofaas
def test_failed_loadtest_writes_failure_metadata(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "nanolab.runner.build_scenario_workflow",
        lambda *args, **kwargs: _sonata_workflow(fails="load exploded"),
    )
    monkeypatch.setattr(
        "nanolab.application.execution.resolve_loadtest_urls",
        lambda *args, **kwargs: ("http://stack:30080", "http://stack:30090"),
    )

    result = CliRunner().invoke(
        app,
        [
            "run",
            "autoscaling-cycle-k8s.yaml",
            "--run-dir",
            str(tmp_path),
        ],
    )

    assert result.exit_code != 0
    metadata = json.loads((tmp_path / "run-metadata.json").read_text(encoding="utf-8"))
    assert metadata["status"] == "failed"
    assert metadata["error"] == "load exploded"
    assert metadata["tasks"][-1]["status"] == "failed"


def test_run_rejects_provisioning_for_local_environment() -> None:
    result = CliRunner().invoke(
        app,
        ["run", "deployment-lifecycle-container.yaml", "--provision"],
    )

    assert result.exit_code != 0
    assert "No such option" in result.output


def test_inspect_renders_validated_configuration() -> None:
    result = CliRunner().invoke(app, ["inspect", "cli-contract-k8s.yaml"])

    assert result.exit_code == 0
    assert '"workflow": "cli"' in result.stdout


def test_inspect_renders_recipe_profile_as_json_path() -> None:
    result = CliRunner().invoke(app, ["inspect", "autoscaling-cycle-container.yaml"])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["recipeProfile"].endswith("/recipes/loadtest-container-jvm.yaml")


@pytest.mark.nanofaas
def test_plan_can_select_one_task() -> None:
    result = CliRunner().invoke(
        app,
        [
            "plan",
            "deployment-lifecycle-k8s.yaml",
            "--only",
            "invoke-word-stats-java",
        ],
    )

    assert result.exit_code == 0
    assert "invoke-word-stats-java" in result.stdout
    assert "build-image-word-stats-java" not in result.stdout


@pytest.mark.nanofaas
def test_recipe_plan_rejects_external_ssh_environment(tmp_path: Path) -> None:
    environment = tmp_path / "external.yaml"
    environment.write_text(
        "provider: external\nroles:\n  stack:\n"
        "    host: vm.example\n    user: ubuntu\n",
        encoding="utf-8",
    )

    result = CliRunner().invoke(
        app,
        [
            "plan",
            "deployment-lifecycle-k8s.yaml",
            "--environment",
            str(environment),
        ],
    )

    assert result.exit_code == 2
    assert "recipe k8s validate runs on local, multipass, not external" in (
        result.output
    )


@pytest.mark.nanofaas
def test_plan_builds_loadtest_with_operational_defaults(tmp_path: Path) -> None:
    scenario = tmp_path / "autoscaling-cycle-k8s.yaml"
    scenario.write_text(
        "workflow: loadtest\nfunctions:\n  - word-stats-java\n", encoding="utf-8"
    )

    result = CliRunner().invoke(app, ["plan", str(scenario)])

    assert result.exit_code == 0
    # The eight load steps are one composite now, so the plan names the load test
    # rather than its internals.
    assert "010.run-the-load-test" in result.stdout
    assert "008.acquire-helm-release-nanofaas" in result.stdout


@pytest.mark.nanofaas
def test_plan_renders_the_compiled_cli_workflow() -> None:
    result = CliRunner().invoke(app, ["plan", "cli-contract-container.yaml"])

    assert result.exit_code == 0, result.output
    assert "001.build-nanofaas-cli" in result.stdout
    assert "025.release-local-registry" in result.stdout


@pytest.mark.nanofaas
def test_plan_slices_the_cli_workflow_by_sonata_slug() -> None:
    result = CliRunner().invoke(
        app,
        [
            "plan",
            "cli-contract-container.yaml",
            "--only",
            "list-functions",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "acquire-local-control-plane" in result.stdout
    assert "acquire-word-stats-java" in result.stdout
    assert "list-functions" in result.stdout
    assert "release-word-stats-java" in result.stdout
    assert "release-local-control-plane" in result.stdout
    assert "build-nanofaas-cli" not in result.stdout


@pytest.mark.nanofaas
def test_run_passes_the_requested_selection_to_sonata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = MagicMock()
    observers = (object(),)
    monkeypatch.setattr(
        runner_module, "build_scenario_workflow", MagicMock(return_value=workflow)
    )
    monkeypatch.setattr(
        runner_module,
        "scenario_observers",
        lambda _scenario_path: observers,
    )

    result = CliRunner().invoke(
        app,
        ["run", "cli-contract-container.yaml", "--only", "list-functions"],
    )

    assert result.exit_code == 0, result.output
    workflow.run.assert_called_once_with(
        select=Selection(only="list-functions", start=None, until=None),
        observers=observers,
        journal=ANY,
        resume=False,
        verifiers={},
    )


@pytest.mark.nanofaas
def test_plan_reports_an_invalid_sonata_slug_without_a_traceback() -> None:
    result = CliRunner().invoke(
        app,
        [
            "plan",
            "cli-contract-container.yaml",
            "--only",
            "cli.function.list",
        ],
    )

    assert result.exit_code != 0
    assert "no task matches slug 'cli.function.list'" in result.output
    assert "Traceback" not in result.output


@pytest.mark.nanofaas
@pytest.mark.parametrize("keep", [False, True])
def test_containerd_recipe_run_hands_keep_to_the_workflow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, keep: bool
) -> None:
    """A kept systemd unit still needs its staged launcher and JAR.

    The remote stage's resource owns its cleanup, so `keep` reaching the
    workflow is what keeps it.
    """
    scenario_path = (
        discover_tool_root() / "scenarios/deployment-lifecycle-containerd.yaml"
    )
    scenario = product_module.load_scenario(scenario_path)
    environment = product_module.EnvironmentConfig.model_validate(
        {
            "provider": "multipass",
            "roles": {"stack": {"name": "rootless-stack"}},
            "containerdMavenRepository": str(tmp_path),
        }
    )
    workflow = MagicMock()
    monkeypatch.setattr(runner_module, "provisioning_context", lambda *_: nullcontext())
    monkeypatch.setattr(runner_module, "_build_run_workflow", lambda **_: workflow)
    monkeypatch.setattr(
        runner_module, "_run_selected_workflow", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(runner_module, "scenario_observers", lambda _: ())

    runner_module.execute_workflow(
        sink=MagicMock(),
        scenario_config=scenario,
        environment_config=environment,
        paths=product_module.default_tool_paths(),
        keep=keep,
        control_plane_url=None,
        prometheus_url=None,
        effective_run_dir=tmp_path / "run",
        only=None,
        start=None,
        until=None,
        scenario=scenario_path,
    )

    assert workflow.keep is keep


@pytest.mark.parametrize("extra", [[], ["--keep"]])
def test_recipe_soak_reaches_own_preflight(monkeypatch, extra):
    scenario = (
        discover_tool_root() / "scenarios/memory-soak-smoke-recipe-container.yaml"
    )
    monkeypatch.setattr(
        runner_module,
        "missing_executables",
        lambda commands: ["controlled-missing-k6"],
    )
    result = CliRunner().invoke(app, ["run", str(scenario), *extra])
    assert result.exit_code == 2
    assert "soak requires local executables: controlled-missing-k6" in result.output


@pytest.mark.parametrize("command", ["plan", "run"])
@pytest.mark.parametrize(
    "preset",
    [
        "experiment-01.yaml",
        "experiment-01-pilot.yaml",
        "experiment-01-rust.yaml",
        "experiment-02-rust.yaml",
    ],
)
def test_compare_only_presets_name_their_entry_point(
    command: str, preset: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a refused scenario must not reach provisioning")

    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment", refuse
    )
    monkeypatch.setattr(subprocess, "Popen", refuse)
    result = CliRunner().invoke(app, [command, preset])
    assert result.exit_code == 2, repr(result.exception)
    assert f"nanolab compare {preset}" in " ".join(result.output.split())


@pytest.mark.parametrize("backend", ["k8s", "containerd"])
def test_platform_validation_rejects_missing_sources_before_vm(
    tmp_path, monkeypatch, backend
):
    """Do not start a VM when its source inputs are known to be unavailable."""
    scenario_path = (
        discover_tool_root() / f"scenarios/deployment-lifecycle-{backend}.yaml"
    )
    scenario = product_module.load_scenario(scenario_path)
    environment = product_module.EnvironmentConfig.model_validate(
        {
            "provider": "multipass",
            "roles": {"stack": {"name": "unreachable"}},
            "containerdMavenRepository": str(tmp_path),
        }
    )
    (tmp_path / "bom.yaml").write_text("sources: {}")
    monkeypatch.delenv("NANOFAAS_FUNCTIONS_ROOT", raising=False)
    monkeypatch.setattr(
        runner_module,
        "provisioning_context",
        lambda *_: pytest.fail("unexpected provisioning"),
    )
    missing = "NANOFAAS_FUNCTIONS_ROOT"
    with pytest.raises(runner_module.RunInputError, match=missing):
        runner_module.execute_workflow(
            sink=MagicMock(),
            scenario_config=scenario,
            environment_config=environment,
            paths=ToolPaths.from_roots(tmp_path, discover_tool_root()),
            keep=False,
            control_plane_url=None,
            prometheus_url=None,
            effective_run_dir=tmp_path / "run",
            only=None,
            start=None,
            until=None,
            scenario=scenario_path,
        )
