"""Choose and build the plan a scenario's workflow names.

The CLI and the TUI run scenarios the same way: one builder per workflow,
with the bindings, run directories and remote roots that workflow needs.
"""

from __future__ import annotations

import shutil
import tempfile
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from uuid import uuid4

from sonata_engine import Workflow, WorkflowObserver
from sonata_tasks.execution.bindings import RoleBindings

from nanolab.application.execution import build_role_bindings
from nanolab.application.run_options import refuse_foreign_server
from nanolab.application.vm_provider import vm_request_for_role
from nanolab.comparison.profiles import PreparedComparison
from nanolab.config import EnvironmentConfig, ScenarioConfig
from nanolab.config.one_shot import queue_category
from nanolab.plans.cli import build_cli_plan
from nanolab.plans.loadtest import build_loadtest_plan
from nanolab.plans.offload import build_offload_plan
from nanolab.plans.offload_loadtest import build_offload_loadtest_plan
from nanolab.plans.runtime_comparison import (
    build_runtime_comparison_plan,
    is_runtime_comparison,
)
from nanolab.plans.validate import (
    build_validate_plan,
    recipe_run_tag,
    require_recipe_environment,
)
from nanolab.tasks.loadtest.adapters import HttpPrometheusClient
from nanolab.tasks.loadtest.ports import RemoteFileFetcher
from nanolab.tasks.recipes.remote import remote_recipe_root
from nanolab.tasks.telegram import telegram_observer_from_environment
from nanolab.workspace.paths import ToolPaths, default_tool_paths

LOCAL_PROMETHEUS_URL = "http://127.0.0.1:9090"
_NODE_PORT_URL = "http://127.0.0.1:30080"


def scenario_observers(scenario_path: Path) -> tuple[WorkflowObserver, ...]:
    """Return the observers a run of this scenario reports to, if any."""
    observer = telegram_observer_from_environment(scenario_path.name)
    return (observer,) if observer is not None else ()


# The workflows that build on this host. One-shot builds nothing here (its
# distributions are prebuilt); idle-reactivation and module-cost build on
# their remote machines; contract runs shipped artifacts.
_STAGED_WORKFLOWS = frozenset(
    {
        "validate",
        "cli",
        "loadtest",
        "offload",
        "offload-loadtest",
        "soak",
        "heap-analysis",
    }
)


@dataclass(frozen=True)
class _Request:
    """What every builder may need, resolved once."""

    scenario: ScenarioConfig
    environment: EnvironmentConfig
    bindings: RoleBindings
    fetcher: RemoteFileFetcher | None
    paths: ToolPaths
    stage: Path | None
    control_plane_url: str | None
    prometheus_url: str
    run_dir: Path | None
    dry_run: bool
    prepared_comparison: PreparedComparison | None
    scenario_path: Path | None

    def fresh_run_dir(self) -> Path:
        """Return the operator's directory, or a new one named after the workflow."""
        name = f"{self.scenario.workflow}-{uuid4().hex}"
        return self.run_dir or self.paths.runs_dir / name

    def labelled_prometheus(self) -> HttpPrometheusClient:
        """Return a client that keeps the labels a paired measurement compares."""
        return HttpPrometheusClient(self.prometheus_url, preserve_labels=True)


def _contract(request: _Request) -> Workflow:
    from nanolab.plans.contract import build_contract_plan

    if request.scenario_path is None:
        raise ValueError("contract requires the resolved scenario path")
    return build_contract_plan(
        request.scenario,
        request.bindings,
        repo_root=request.paths.nanofaas_root,
        environment=request.environment,
        run_dir=request.run_dir or request.paths.runs_dir / "contract-preview",
        scenario_path=request.scenario_path,
    )


def _soak(request: _Request) -> Workflow:
    from nanolab.plans.soak import build_soak_plan, unique_soak_run_dir

    if (
        request.scenario.backend == "container"
        and request.environment.provider != "local"
    ):
        raise ValueError("soak currently requires a local container environment")
    return build_soak_plan(
        request.scenario,
        request.environment,
        request.bindings,
        run_dir=request.run_dir or unique_soak_run_dir(request.paths.runs_dir),
        repo_root=request.paths.nanofaas_root,
        tool_root=request.paths.tool_root,
    )


def _heap_analysis(request: _Request) -> Workflow:
    from nanolab.plans.heap_analysis import (
        build_heap_analysis_plan,
        unique_heap_analysis_run_dir,
    )

    if request.environment.provider != "local":
        raise ValueError(
            "heap analysis currently requires a local container environment"
        )
    return build_heap_analysis_plan(
        request.scenario,
        request.environment,
        request.bindings,
        run_dir=request.run_dir or unique_heap_analysis_run_dir(request.paths.runs_dir),
        repo_root=request.paths.nanofaas_root,
        tool_root=request.paths.tool_root,
    )


def _module_cost(request: _Request) -> Workflow:
    from nanolab.plans.module_cost import build_module_cost_plan

    return build_module_cost_plan(
        request.scenario,
        request.environment,
        request.bindings,
        control_plane_url=request.control_plane_url or _NODE_PORT_URL,
        prometheus_client=request.labelled_prometheus(),
        run_dir=request.run_dir or Path("/data/module-cost") / f"run-{uuid4().hex}",
        repo_root=request.paths.nanofaas_root,
        fetcher=request.fetcher,
    )


def _idle_reactivation(request: _Request) -> Workflow:
    from nanolab.plans.idle_reactivation import build_idle_reactivation_plan

    return build_idle_reactivation_plan(
        request.scenario,
        request.environment,
        request.bindings,
        control_plane_url=request.control_plane_url or _NODE_PORT_URL,
        prometheus_client=request.labelled_prometheus(),
        run_dir=request.fresh_run_dir(),
        repo_root=request.paths.nanofaas_root,
        tool_root=request.paths.tool_root,
        fetcher=request.fetcher,
    )


def _validate(request: _Request) -> Workflow:
    return build_validate_plan(
        request.scenario,
        request.bindings,
        repo_root=request.paths.nanofaas_root,
        tool_root=request.paths.tool_root,
        environment=request.environment,
        run_dir=request.run_dir or request.paths.runs_dir / "recipe-preview",
    )


def _offload(request: _Request) -> Workflow:
    return build_offload_plan(
        request.scenario,
        request.bindings,
        repo_root=request.paths.nanofaas_root,
        build_root=request.stage,
    )


def _offload_loadtest(request: _Request) -> Workflow:
    return build_offload_loadtest_plan(
        request.scenario,
        request.environment,
        request.bindings,
        run_dir=request.fresh_run_dir(),
        repo_root=request.paths.nanofaas_root,
        tool_root=request.paths.tool_root,
        fetcher=request.fetcher,
        dry_run=request.dry_run,
    )


def _cli(request: _Request) -> Workflow:
    refuse_foreign_server(request.scenario, request.control_plane_url)
    return build_cli_plan(
        request.scenario,
        request.bindings,
        repo_root=request.paths.nanofaas_root,
        environment=request.environment,
        run_dir=request.run_dir,
        build_root=request.stage,
        distribution=request.paths.distribution,
        cli_distribution=request.paths.cli_distribution,
    )


def _loadtest(request: _Request) -> Workflow:
    """Build a load test or the runtime comparison, one in all but its plan."""
    builder = (
        build_runtime_comparison_plan
        if is_runtime_comparison(request.scenario)
        else build_loadtest_plan
    )
    if request.prepared_comparison is not None:
        builder = partial(
            build_runtime_comparison_plan, prepared=request.prepared_comparison
        )
    return builder(
        request.scenario,
        request.environment,
        request.bindings,
        control_plane_url=request.control_plane_url or "http://127.0.0.1:8080",
        prometheus_client=HttpPrometheusClient(request.prometheus_url),
        run_dir=request.fresh_run_dir(),
        fetcher=request.fetcher,
        repo_root=request.paths.nanofaas_root,
        tool_root=request.paths.tool_root,
    )


_BUILDERS: dict[str, Callable[[_Request], Workflow]] = {
    "contract": _contract,
    "soak": _soak,
    "heap-analysis": _heap_analysis,
    "module-cost": _module_cost,
    "idle-reactivation": _idle_reactivation,
    "validate": _validate,
    "offload": _offload,
    "offload-loadtest": _offload_loadtest,
    "cli": _cli,
}


def _with_queue_logger(scenario: ScenarioConfig, paths: ToolPaths) -> ScenarioConfig:
    """Name the queue's logger, which depends on the selected server."""
    logs = scenario.one_shot.observability.logs if scenario.one_shot else None
    if logs is None or not logs.enabled or logs.queue_logger is not None:
        return scenario
    scenario = scenario.model_copy(deep=True)
    assert scenario.one_shot is not None  # nosec B101 - copied above
    scenario.one_shot.observability.logs.queue_logger = queue_category(
        paths.nanofaas_root
    )
    return scenario


def _build_one_shot(
    scenario: ScenarioConfig,
    environment: EnvironmentConfig,
    paths: ToolPaths,
    run_dir: Path | None,
    *,
    dry_run: bool,
) -> Workflow:
    from nanolab.one_shot.infrastructure import PLANNING
    from nanolab.plans.one_shot_calibration import build_one_shot_calibration_plan
    from nanolab.plans.one_shot_experiment import build_one_shot_experiment_plan
    from nanolab.plans.one_shot_qualification import build_one_shot_qualification_plan

    build = partial(
        {
            "one-shot-calibration": build_one_shot_calibration_plan,
            "one-shot-qualification": build_one_shot_qualification_plan,
            "one-shot-experiment": build_one_shot_experiment_plan,
        }[scenario.workflow],
        _with_queue_logger(scenario, paths),
        environment,
        repo_root=paths.nanofaas_root,
    )
    if not dry_run:
        return build(run_dir=run_dir or paths.runs_dir / f"one-shot-{uuid4().hex}")
    # A plan composes against scratch, removed with the workflow, and never
    # probes a host: an operator's runs and --run-dir stay untouched.
    scratch = Path(tempfile.mkdtemp(prefix="nanolab-one-shot-plan-"))
    planning = PLANNING.set(True)
    try:
        workflow = build(run_dir=scratch / "run")
    except BaseException:
        shutil.rmtree(scratch, ignore_errors=True)
        raise
    finally:
        PLANNING.reset(planning)
    weakref.finalize(workflow, shutil.rmtree, scratch, ignore_errors=True)
    return workflow


def _remote_project_root(
    scenario: ScenarioConfig,
    environment: EnvironmentConfig,
    prepared: PreparedComparison | None,
    run_dir: Path | None,
) -> str | None:
    """Return where a VM finds the sources, when not in the synced checkout."""
    if (
        scenario.workflow == "validate"
        and scenario.backend in {"k8s", "containerd"}
        and scenario.recipe_profile is not None
    ):
        require_recipe_environment(scenario, environment)
        if environment.provider == "multipass":
            if run_dir is None:
                raise ValueError("recipe validation requires a run directory")
            stack = vm_request_for_role(environment, "stack")
            return str(remote_recipe_root(stack, recipe_run_tag(run_dir)) / "source")
    return str(prepared.remote_source) if prepared is not None else None


def build_scenario_workflow(
    scenario: ScenarioConfig,
    environment: EnvironmentConfig,
    *,
    paths: ToolPaths | None = None,
    control_plane_url: str | None = None,
    prometheus_url: str = LOCAL_PROMETHEUS_URL,
    run_dir: Path | None = None,
    dry_run: bool = False,
    prepared_comparison: PreparedComparison | None = None,
    scenario_path: Path | None = None,
) -> Workflow:
    """Return the workflow that runs `scenario` on `environment`.

    `paths` defaults to the operator's tool paths. Without `run_dir`, each
    workflow picks its own default under them.
    """
    paths = paths or default_tool_paths()
    if scenario.workflow.startswith("one-shot-"):
        return _build_one_shot(scenario, environment, paths, run_dir, dry_run=dry_run)
    if (
        scenario.workflow in {"validate", "loadtest"}
        and scenario.recipe_profile is not None
        and run_dir is None
    ):
        name = "recipe-preview" if dry_run else f"recipe-{uuid4().hex}"
        run_dir = paths.runs_dir / name
    if prepared_comparison is not None and (
        scenario.workflow != "loadtest" or not is_runtime_comparison(scenario)
    ):
        raise ValueError("prepared comparison can only be used by runtime comparison")
    # The host builds in a copy of the checkout, never in the checkout itself;
    # VMs build in the copy synced to them. One copy beside the runs, never in
    # a run root, whose artifact budget would count it; runs of the same
    # inputs reuse it, so builds stay incremental.
    prebuilt_cli = scenario.workflow == "cli" and paths.distribution is not None
    stage = (
        paths.runs_dir / "staged-source"
        if scenario.workflow in _STAGED_WORKFLOWS and not prebuilt_cli
        else None
    )
    bindings, fetcher = build_role_bindings(
        environment,
        repo_root=paths.nanofaas_root,
        remote_project_root=_remote_project_root(
            scenario, environment, prepared_comparison, run_dir
        ),
        stage=stage,
    )
    return _BUILDERS.get(scenario.workflow, _loadtest)(
        _Request(
            scenario=scenario,
            environment=environment,
            bindings=bindings,
            fetcher=fetcher,
            paths=paths,
            stage=stage,
            control_plane_url=control_plane_url,
            prometheus_url=prometheus_url,
            run_dir=run_dir,
            dry_run=dry_run,
            prepared_comparison=prepared_comparison,
            scenario_path=scenario_path,
        )
    )
