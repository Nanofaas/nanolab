import sys
import textwrap
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, cast

import pytest
import typer
from typer.testing import CliRunner

import nanolab.runner as runner_module
from nanolab.workspace.paths import ToolPaths


def _heap_analysis_scenario_yaml(tmp_path: Path) -> Path:
    """Build a minimal, fully valid heap-analysis scenario file for CLI tests.

    Every selected function needs its own role and image: `workload.rates`,
    `roles`, `images` and `functions` must all name the same set, or the
    scenario is rejected before a run can start.
    """
    scenario = tmp_path / "heap-analysis.yaml"
    scenario.write_text(
        textwrap.dedent(
            """
            workflow: heap-analysis
            backend: container
            functions: [word-stats-java, word-stats-javascript]
            heapAnalysis:
              target: control-plane
              warmup_s: 2
              steady_s: 4
              drain_s: 3
              roles:
                control-plane:
                  runtime: jvm
                  expected_cpu: 2.0
                  memory_limit_bytes: 1073741824
                  required_metrics: [process_rss_bytes, cgroup_memory_usage_bytes]
                  required_capabilities: [rss, cgroup]
                  runtime_options: [-Xmx512m]
                  collection_sources: [procfs, cgroup]
                word-stats-java:
                  runtime: jvm
                  expected_cpu: 2.0
                  memory_limit_bytes: 1073741824
                  required_metrics: [process_rss_bytes, cgroup_memory_usage_bytes]
                  required_capabilities: [rss, cgroup]
                  runtime_options: []
                  collection_sources: [procfs, cgroup]
                word-stats-javascript:
                  runtime: node
                  expected_cpu: 1.0
                  memory_limit_bytes: 536870912
                  required_metrics: [process_rss_bytes, cgroup_memory_usage_bytes]
                  required_capabilities: [rss, cgroup]
                  runtime_options: []
                  collection_sources: [procfs, cgroup]
              images:
                control-plane: {variant: jvm, platform: linux/amd64}
                word-stats-java: {variant: jvm, platform: linux/amd64}
                word-stats-javascript: {variant: default, platform: linux/amd64}
              workload:
                rates: {word-stats-java: 100, word-stats-javascript: 100}
                preallocated_vus: 200
                max_vus: 200
                max_error_ratio: 0
                max_dropped_iterations: 0
              max_dumps: 2
              max_dump_bytes: 1073741824
              artifact_limit_bytes: 4294967296
              diagnostic_timeout_s: 60
              mat_memory_mib: 2048
              mat_cpus: 2.0
              mat_timeout_s: 300
            """
        ).replace("DIGEST", "a" * 64)
    )
    return scenario


@pytest.mark.parametrize(
    ("status", "code"),
    [("PASS", 0), ("FAIL", 1), ("INCONCLUSIVE", 2), ("ABORTED", 130)],
)
def test_exit_codes_preserve_verdict(status, code):
    from nanolab.cli.soak import soak_exit_code

    assert soak_exit_code(status) == code


@pytest.mark.parametrize(
    "selection",
    [{"resume": True}, {"only": "steady"}, {"start": "drain"}, {"until": "steady"}],
)
def test_soak_cannot_resume_or_select_partial_lifetime(selection):
    from nanolab.runner.soak import validate_soak_selection

    options = {"resume": False, "only": None, "start": None, "until": None}
    options.update(selection)
    with pytest.raises(ValueError, match=r"soak requires its complete"):
        validate_soak_selection(**options)


def test_whole_run_selection_is_allowed():
    from nanolab.runner.soak import validate_soak_selection

    validate_soak_selection(resume=False, only=None, start=None, until=None)


def test_missing_or_invalid_terminal_never_passes(tmp_path):
    from nanolab.cli.soak import terminal_status

    assert terminal_status(tmp_path) == "INCONCLUSIVE"
    (tmp_path / "terminal.json").write_text('{"status":"PASS"}')
    assert terminal_status(tmp_path) == "INCONCLUSIVE"
    (tmp_path / "terminal.json").write_text(
        '{"schema":"nanolab-soak-v1","status":"PASS"}'
    )
    assert terminal_status(tmp_path) == "PASS"


def test_policy_overlay_is_explicit_and_only_replaces_criteria(tmp_path):
    from nanolab.application.inputs import load_soak_policy

    policy = tmp_path / "policy.yaml"
    policy.write_text("schema: nanolab-soak-policy-v1\ncriteria:\n  - id: chosen\n")
    data = {
        "workflow": "soak",
        "soakPolicyFile": "policy.yaml",
        "soak": {"criteria": [], "purpose": "p24"},
    }
    resolved, receipt = load_soak_policy(data, tmp_path / "scenario.yaml")
    assert receipt is not None
    soak = cast("dict[str, Any]", resolved["soak"])
    assert soak["criteria"] == [{"id": "chosen"}]
    assert soak["purpose"] == "p24"
    assert "soakPolicyFile" not in resolved
    assert data["soak"]["criteria"] == []
    assert receipt["sha256"] and receipt["resolved_criteria_fingerprint"]


def test_policy_cannot_override_images_or_timing(tmp_path):
    from nanolab.application.inputs import load_soak_policy

    (tmp_path / "policy.yaml").write_text(
        "schema: nanolab-soak-policy-v1\ncriteria: []\nimages: {}\n"
    )
    with pytest.raises(ValueError, match=r"soak policy must contain schema"):
        load_soak_policy(
            {"workflow": "soak", "soakPolicyFile": "policy.yaml", "soak": {}},
            tmp_path / "scenario.yaml",
        )


def test_missing_policy_is_not_filled_with_permissive_defaults(tmp_path):
    from nanolab.application.inputs import load_soak_policy

    with pytest.raises(ValueError, match="required soak policy file unavailable"):
        load_soak_policy(
            {"workflow": "soak", "soakPolicyFile": "missing.yaml", "soak": {}},
            tmp_path / "scenario.yaml",
        )


def test_soak_routes_before_comparison_and_plan_has_no_side_effects(
    tmp_path, monkeypatch
):
    from nanolab.plans import dispatch
    from nanolab.plans.soak import unique_soak_run_dir

    calls = []
    module = ModuleType("nanolab.plans.soak")
    module.unique_soak_run_dir = unique_soak_run_dir  # pyright: ignore[reportAttributeAccessIssue]
    module.build_soak_plan = lambda *args, **kwargs: (  # pyright: ignore[reportAttributeAccessIssue]
        calls.append((args, kwargs)) or "soak-plan"
    )
    monkeypatch.setitem(sys.modules, "nanolab.plans.soak", module)
    bound = {}
    monkeypatch.setattr(
        dispatch,
        "build_role_bindings",
        lambda environment, **kwargs: bound.update(kwargs) or ("bindings", "fetcher"),
    )
    monkeypatch.setattr(
        dispatch,
        "default_tool_paths",
        lambda: SimpleNamespace(
            nanofaas_root=tmp_path, tool_root=tmp_path, runs_dir=tmp_path / "runs"
        ),
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("soak must not fall through to a comparison/loadtest")

    monkeypatch.setattr(dispatch, "is_runtime_comparison", forbidden)
    scenario, environment = (
        SimpleNamespace(workflow="soak", backend="container"),
        SimpleNamespace(provider="local"),
    )
    assert (
        dispatch.build_scenario_workflow(
            cast(Any, scenario), cast(Any, environment), dry_run=True
        )
        == "soak-plan"
    )
    assert calls[0][0] == (scenario, environment, "bindings")
    assert bound["stage"] == tmp_path / "runs/staged-source"
    assert not (tmp_path / "runs").exists()


def test_soak_default_run_directories_are_unique(tmp_path):
    from nanolab.runner import default_run_dir as _default_run_dir

    assert _default_run_dir(None, "soak", tmp_path) != _default_run_dir(
        None, "soak", tmp_path
    )


def test_tui_forwards_soak_dry_run(monkeypatch):
    from nanolab.tui import app

    calls = []
    monkeypatch.setattr(
        app,
        "build_scenario_workflow",
        lambda *args, **kwargs: calls.append(kwargs) or "soak",
    )
    assert (
        app.NanofaasTUI._build_workflow(
            SimpleNamespace(workflow="soak"), object(), dry_run=True
        )
        == "soak"
    )
    assert calls == [{"dry_run": True}]


def test_offline_command_is_registered_and_preserves_inconclusive(
    tmp_path, monkeypatch
):
    from nanolab.cli import product, soak
    from nanolab.tasks.soak.models import CriterionResult

    monkeypatch.setattr(
        soak,
        "evaluate_run",
        lambda *args: (
            CriterionResult("coverage", "INCONCLUSIVE", "missing receipts", ()),
        ),
    )
    report = tmp_path / "report.json"
    report.write_text("{}")
    monkeypatch.setattr(soak, "write_report", lambda *args: report)
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(app, ["soak-evaluate", str(tmp_path)])
    assert result.exit_code == 2
    assert "INCONCLUSIVE" in result.output
    assert str(report) in result.output


def test_soak_success_metadata_uses_terminal_status(tmp_path, monkeypatch):
    (tmp_path / "terminal.json").write_text(
        '{"schema":"nanolab-soak-v1","status":"INCONCLUSIVE"}'
    )
    calls = []
    monkeypatch.setattr(
        runner_module,
        "_write_run_metadata",
        lambda *args, **kwargs: calls.append(kwargs),
    )
    monkeypatch.setattr(runner_module, "execute_workflow", lambda **_kwargs: None)
    monkeypatch.setattr(
        "nanolab.tasks.soak.workflow.finalize_soak_terminal", lambda *_args: None
    )
    monkeypatch.setattr(runner_module, "git_provenance", lambda _root: {})
    runner_module.run_and_record(
        sink=None,
        scenario_config=SimpleNamespace(workflow="soak"),  # pyright: ignore[reportArgumentType]
        environment_config=None,  # pyright: ignore[reportArgumentType]
        scenario_path=Path("scenario.yaml"),
        environment_path=None,
        paths=ToolPaths.from_roots(tmp_path, tmp_path, workspace_root=tmp_path),
        keep=False,
        run_dir=tmp_path,
    )
    assert calls[0]["status"] == "inconclusive"


def test_heap_analysis_routes_before_comparison_and_plan_has_no_side_effects(
    tmp_path, monkeypatch
):
    from nanolab.plans import dispatch

    calls = []
    module = ModuleType("nanolab.plans.heap_analysis")
    module.build_heap_analysis_plan = lambda *args, **kwargs: (  # pyright: ignore[reportAttributeAccessIssue]
        calls.append((args, kwargs)) or "heap-analysis-plan"
    )
    module.unique_heap_analysis_run_dir = lambda runs_dir: runs_dir / "heap-analysis-x"  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.setitem(sys.modules, "nanolab.plans.heap_analysis", module)
    bound = {}
    monkeypatch.setattr(
        dispatch,
        "build_role_bindings",
        lambda environment, **kwargs: bound.update(kwargs) or ("bindings", "fetcher"),
    )
    monkeypatch.setattr(
        dispatch,
        "default_tool_paths",
        lambda: SimpleNamespace(
            nanofaas_root=tmp_path, tool_root=tmp_path, runs_dir=tmp_path / "runs"
        ),
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("heap-analysis must not fall through to a loadtest")

    monkeypatch.setattr(dispatch, "is_runtime_comparison", forbidden)
    scenario, environment = (
        SimpleNamespace(workflow="heap-analysis"),
        SimpleNamespace(provider="local"),
    )
    assert (
        dispatch.build_scenario_workflow(
            cast(Any, scenario), cast(Any, environment), dry_run=True
        )
        == "heap-analysis-plan"
    )
    assert calls[0][0] == (scenario, environment, "bindings")
    assert bound["stage"] == tmp_path / "runs/staged-source"
    assert not (tmp_path / "runs").exists()


@pytest.mark.nanofaas
def test_heap_analysis_rejects_non_local_environment(monkeypatch):
    from nanolab.plans import dispatch

    monkeypatch.setattr(
        dispatch,
        "build_role_bindings",
        lambda environment, **_kwargs: ("bindings", "fetcher"),
    )
    scenario, environment = (
        SimpleNamespace(workflow="heap-analysis"),
        SimpleNamespace(provider="azure"),
    )
    with pytest.raises(ValueError, match="requires a local container environment"):
        dispatch.build_scenario_workflow(cast(Any, scenario), cast(Any, environment))


def test_heap_analysis_default_run_directories_are_unique(tmp_path):
    from nanolab.runner import default_run_dir as _default_run_dir

    first = _default_run_dir(None, "heap-analysis", tmp_path)
    second = _default_run_dir(None, "heap-analysis", tmp_path)
    assert first != second
    assert first is not None and first.name.startswith("heap-analysis-")


def test_run_rejects_heap_analysis_endpoint_override(tmp_path):
    from nanolab.cli import product

    scenario = _heap_analysis_scenario_yaml(tmp_path)
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(
        app, ["run", str(scenario), "--control-plane-url", "http://x"]
    )
    assert result.exit_code != 0
    assert "heap analysis owns its endpoints" in result.output


def test_run_rejects_keep_for_heap_analysis(tmp_path):
    from nanolab.cli import product

    scenario = _heap_analysis_scenario_yaml(tmp_path)
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(app, ["run", str(scenario), "--keep"])
    assert result.exit_code != 0
    assert "--keep is not supported for heap analysis" in result.output


def test_run_requires_docker_and_k6_for_heap_analysis(tmp_path, monkeypatch):
    from nanolab.cli import product

    scenario = _heap_analysis_scenario_yaml(tmp_path)
    monkeypatch.setattr(
        runner_module, "missing_executables", lambda tools=(): ("docker",)
    )
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(app, ["run", str(scenario)])
    assert result.exit_code != 0
    assert "heap analysis requires local executables: docker" in result.output


def test_plan_rejects_heap_analysis_endpoint_override(tmp_path):
    from nanolab.cli import product

    scenario = _heap_analysis_scenario_yaml(tmp_path)
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(
        app, ["plan", str(scenario), "--prometheus-url", "http://x"]
    )
    assert result.exit_code != 0
    assert "heap analysis owns its endpoints" in result.output


@pytest.mark.parametrize(
    "selection",
    [
        ["--resume"],
        ["--only", "steady"],
        ["--from", "drain"],
        ["--until", "steady"],
        [],
    ],
)
def test_p24_recipe_saved_evidence_is_not_resumed_or_republished(
    tmp_path, monkeypatch, selection
):
    from nanolab.cli import product
    from tests.soak.test_recipe import P24_SCENARIO

    def forbidden(*args, **kwargs):
        raise AssertionError("saved soak evidence reached workflow/build execution")

    monkeypatch.setattr(runner_module, "build_scenario_workflow", forbidden)
    monkeypatch.setattr("nanolab.runner.missing_executables", lambda tools=(): ("k6",))
    # Empty selection still rejects an already used directory.
    (tmp_path / "original-evidence.json").write_text('{"legacy":true}')
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(
        app, ["run", str(P24_SCENARIO), "--run-dir", str(tmp_path), *selection]
    )
    assert result.exit_code != 0
    assert "saved soak evidence reached" not in result.output
    assert (
        "unsupported" in result.output
        or "only supported" in result.output
        or "already contains evidence" in result.output
    )
    assert (tmp_path / "original-evidence.json").read_text() == '{"legacy":true}'


def test_p24_recipe_offline_evaluation_never_builds(tmp_path, monkeypatch):
    import json

    from nanolab.cli import product
    from nanolab.tasks.soak import recipe

    def forbidden(*args, **kwargs):
        raise AssertionError("offline evaluation published images")

    monkeypatch.setattr(recipe, "publish_soak_recipe", forbidden)
    # A P24 label with no lifetime/source/prerequisite manifest is incomplete.
    (tmp_path / "evaluation-input.json").write_text(
        json.dumps(
            {
                "schema": "nanolab-soak-v1",
                "purpose": "p24",
                "targets": [],
                "criteria": [],
            }
        )
    )
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(app, ["soak-evaluate", str(tmp_path)])
    assert result.exit_code == 2
    report = json.loads(next(tmp_path.glob("evaluations/*/report.json")).read_text())
    assert report["status"] == "INCONCLUSIVE" and report["p24_qualified"] is False


@pytest.mark.parametrize("workflow", ["loadtest", "offload-loadtest"])
def test_load_run_directories_are_unique_by_default(tmp_path, workflow):
    """Reproduced: both used runs/latest, so a second run overwrote the first."""
    from nanolab.runner import default_run_dir as _default_run_dir

    first = _default_run_dir(None, workflow, tmp_path)
    second = _default_run_dir(None, workflow, tmp_path)

    assert first != second
    assert first is not None
    assert first.parent == tmp_path
    assert first.name.startswith(f"{workflow}-")


@pytest.mark.parametrize("given", ["run", "run/evidence"])
def test_offline_evaluation_of_the_evidence_directory_sees_an_aborted_run(
    tmp_path, monkeypatch, given
):
    """The documented input is run/evidence; the terminal sits at the run root."""
    from nanolab.cli import product, soak
    from nanolab.tasks.soak.models import CriterionResult
    from nanolab.tasks.soak.workflow import write_terminal_receipt

    evidence = tmp_path / "run" / "evidence"
    evidence.mkdir(parents=True)
    write_terminal_receipt(tmp_path / "run", "ABORTED", reason="operator stop")
    monkeypatch.setattr(
        soak,
        "evaluate_run",
        lambda *args: (CriterionResult("coverage", "PASS", "complete", ()),),
    )
    seen: list[bool] = []

    def report(run_dir, results, aborted):
        seen.append(aborted)
        path = run_dir / "report.json"
        path.write_text('{"status": "ABORTED"}')
        return path

    monkeypatch.setattr(soak, "write_report", report)
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(app, ["soak-evaluate", str(tmp_path / given)])
    assert seen == [True]
    assert result.output.startswith("ABORTED")
    assert result.exit_code == soak.soak_exit_code("ABORTED")


def test_offline_evaluation_prints_the_status_its_report_records(tmp_path, monkeypatch):
    """The report can downgrade PASS when provenance is unavailable."""
    from nanolab.cli import product, soak
    from nanolab.tasks.soak.models import CriterionResult

    monkeypatch.setattr(
        soak,
        "evaluate_run",
        lambda *args: (CriterionResult("coverage", "PASS", "complete", ()),),
    )
    report = tmp_path / "report.json"
    report.write_text('{"schema": "nanolab-soak-v1", "status": "INCONCLUSIVE"}')
    monkeypatch.setattr(soak, "write_report", lambda *args: report)
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(app, ["soak-evaluate", str(tmp_path)])
    assert result.output.startswith("INCONCLUSIVE")
    assert result.exit_code == soak.soak_exit_code("INCONCLUSIVE")


def test_offline_evaluation_never_passes_on_an_unreadable_report(tmp_path, monkeypatch):
    from nanolab.cli import product, soak
    from nanolab.tasks.soak.models import CriterionResult

    monkeypatch.setattr(
        soak,
        "evaluate_run",
        lambda *args: (CriterionResult("coverage", "PASS", "complete", ()),),
    )
    report = tmp_path / "report.json"
    report.write_text("not json")
    monkeypatch.setattr(soak, "write_report", lambda *args: report)
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(app, ["soak-evaluate", str(tmp_path)])
    assert result.output.startswith("INCONCLUSIVE")


def test_a_heap_pass_followed_by_a_failed_outer_release_is_not_a_pass(
    tmp_path, monkeypatch
):
    """Reproduces #87: the CLI printed PASS, recorded passed and exited 0."""
    import json

    from sonata_engine import Workflow

    from nanolab.cli import product
    from nanolab.tasks.resource_tasks import resource_of
    from tests.heap_analysis.test_runtime import FakeSession, build, evidence

    scenario = _heap_analysis_scenario_yaml(tmp_path)
    monkeypatch.setattr(runner_module, "missing_executables", lambda tools=(): ())
    monkeypatch.setattr(runner_module, "git_provenance", lambda root: {})
    monkeypatch.setattr(
        product,
        "default_tool_paths",
        lambda: ToolPaths.from_roots(tmp_path, tmp_path, workspace_root=tmp_path),
    )

    def failing_release(_inputs, _value):
        raise RuntimeError("registry release failed")

    def execute(**kwargs):
        task, _, run_dir = build(tmp_path, FakeSession([], evidence(tmp_path)))
        assert run_dir == kwargs["effective_run_dir"]
        outer = Workflow(workflow_id="heap-analysis")
        registry = resource_of("Own registry", lambda _i: "r", failing_release)
        outer.add(task, requires=(registry,))
        outer.run()

    monkeypatch.setattr(runner_module, "execute_workflow", execute)
    app = typer.Typer()
    product.install_product_commands(app)
    result = CliRunner().invoke(
        app, ["run", str(scenario), "--run-dir", str(tmp_path / "run")]
    )

    terminal = json.loads((tmp_path / "run" / "terminal.json").read_text())
    assert terminal["status"] == "INCONCLUSIVE"
    assert "registry release failed" in terminal["reason"]
    assert result.output.startswith("INCONCLUSIVE")
    assert result.exit_code == 2
    metadata = json.loads((tmp_path / "run" / "run-metadata.json").read_text())
    assert metadata["status"] == "inconclusive"


@pytest.mark.parametrize("workflow", ["soak", "heap-analysis"])
def test_a_run_directory_never_holds_the_staged_checkout(
    tmp_path, monkeypatch, workflow
):
    """Keep the staged checkout out of the run root and its artifact budget.

    Reproduced: a soak with its own directory cloned the checkout into it, and
    the artifact budget counted the clone.
    """
    from nanolab.plans import dispatch
    from nanolab.plans.soak import unique_soak_run_dir

    module = ModuleType(f"nanolab.plans.{workflow.replace('-', '_')}")
    module.unique_soak_run_dir = unique_soak_run_dir  # pyright: ignore[reportAttributeAccessIssue]
    for name in ("build_soak_plan", "build_heap_analysis_plan"):
        setattr(module, name, lambda *args, **kwargs: "plan")
    module.unique_heap_analysis_run_dir = lambda runs: runs / "heap"  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.setitem(sys.modules, module.__name__, module)
    bound = {}
    monkeypatch.setattr(
        dispatch,
        "build_role_bindings",
        lambda environment, **kwargs: bound.update(kwargs) or ("bindings", "fetcher"),
    )
    paths = SimpleNamespace(
        nanofaas_root=tmp_path, tool_root=tmp_path, runs_dir=tmp_path / "runs"
    )
    dispatch.build_scenario_workflow(
        cast(Any, SimpleNamespace(workflow=workflow, backend="container")),
        cast(Any, SimpleNamespace(provider="local")),
        paths=cast(Any, paths),
        run_dir=tmp_path / "runs/my-soak",
        dry_run=True,
    )
    assert bound["stage"] == tmp_path / "runs/staged-source"
