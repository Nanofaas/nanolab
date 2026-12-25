"""The one way a scenario runs: CLI `run`, the TUI and every comparison cell.

`check_run` refuses what a run cannot take, `run_directory` allocates where it
writes, `run_and_record` executes and records it, and `execute_workflow`
provisions, forwards, builds, runs and finalizes. Presentation only maps a
`RunInputError` to its own usage error and a soak status to its own outcome.
"""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Callable, Sequence
from contextlib import ExitStack, nullcontext, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict, cast
from uuid import uuid4

from sonata_engine import (
    AmbiguousTaskStateError,
    CorruptJournalError,
    JournalConfig,
    Selection,
    SelectionError,
    TaskDefinition,
    UnsupportedJournalSchemaError,
    WorkflowObserver,
    WorkflowTopologyMismatchError,
)
from sonata_engine import Workflow as SonataWorkflow
from sonata_engine.workflow.context import bind_workflow_sink

from nanolab.application.execution import build_role_bindings, forward_run_urls
from nanolab.application.provisioning import provisioning_context
from nanolab.application.run_options import (
    RunOptions,
    refuse_foreign_server,
    validate_contract_options,
    validate_heap_options,
    validate_scenario_environment,
)
from nanolab.comparison.profiles import PreparedComparison
from nanolab.config import EnvironmentConfig, ScenarioConfig
from nanolab.functions.catalog import require_supported_runtimes
from nanolab.plans.dispatch import (
    LOCAL_PROMETHEUS_URL,
    build_scenario_workflow,
    scenario_observers,
)
from nanolab.plans.offload_loadtest import format_offload_summary
from nanolab.plans.validate import require_recipe_environment, require_validation_inputs
from nanolab.runner.soak import (
    check_soak_options,
    require_unused_run_dir,
    soak_metadata_status,
)
from nanolab.tasks.recipes.multiarch import is_multiarch_recipe
from nanolab.workspace.paths import ToolPaths
from nanolab.workspace.provenance import git_provenance
from nanolab.workspace.staging import stages_held

# A soak or heap analysis seals its verdict after every release.
SEALED_WORKFLOWS = ("soak", "heap-analysis")
JOURNALED_WORKFLOWS = {"validate", "loadtest", "cli", "offload", "offload-loadtest"}

ARCHIVED_RELEASE_MESSAGE = (
    "Azure scenario archived.\nUse nanolab release plan or nanolab release run."
)


class RunInputError(ValueError):
    """A run the inputs cannot have; presentation reports it as a usage error."""


class _WorkflowArguments(TypedDict, total=False):
    scenario_path: Path | None


class _ComparisonArguments(TypedDict, total=False):
    prepared_comparison: PreparedComparison


def missing_executables(required: tuple[str, ...]) -> list[str]:
    """Return the names in `required` that are not on the host's PATH."""
    return [name for name in required if shutil.which(name) is None]


def validate_paired_options(
    scenario: ScenarioConfig, environment: EnvironmentConfig, options: RunOptions
) -> None:
    """Refuse a partial paired measurement or an environment it cannot measure."""
    from nanolab.config.module_cost import require_module_environment
    from nanolab.plans.idle_reactivation import require_idle_environment

    if scenario.workflow == "module-cost":
        require_module_environment(environment)
        if options.external_urls:
            raise ValueError("module-cost owns its endpoints")
    else:
        require_idle_environment(environment)
    if options.resume or options.keep or options.partial or options.teardown:
        raise ValueError(
            f"{scenario.workflow} requires a complete uninterrupted paired run"
        )


def _require_tools(workflow: str, *names: str) -> None:
    if missing := missing_executables(names):
        raise ValueError(f"{workflow} requires local executables: {', '.join(missing)}")


def check_run(
    scenario: ScenarioConfig,
    environment: EnvironmentConfig,
    *,
    scenario_path: Path,
    environment_path: Path | None,
    **selected: Any,
) -> None:
    """Refuse, before anything starts, what this run cannot take.

    `selected` holds the fields of `RunOptions`; those left out keep their default.
    """
    options = RunOptions(**selected)
    try:
        _check_scenario(scenario, environment, options, scenario_path)
        _check_workflow(scenario, environment, options)
        if scenario.workflow == "release" and environment_path is None:
            raise ValueError("release workflow requires --environment")
        if options.teardown:
            return
        _check_journal(scenario.workflow, options)
        validate_scenario_environment(scenario, environment, keep=options.keep)
        if (
            scenario.workflow == "loadtest"
            and scenario.backend == "container"
            and environment.provider == "local"
            and missing_executables(("k6",))
        ):
            raise ValueError("container load-test requires k6 on the host")
        refuse_foreign_server(scenario, options.control_plane_url)
    except RunInputError:
        raise
    except ValueError as error:
        raise RunInputError(str(error)) from None


def _check_scenario(
    scenario: ScenarioConfig,
    environment: EnvironmentConfig,
    options: RunOptions,
    scenario_path: Path,
) -> None:
    """Refuse a scenario that another command runs, or a recipe left behind."""
    if scenario.workflow == "release" and not options.teardown:
        raise ValueError(ARCHIVED_RELEASE_MESSAGE)
    if scenario.experiment_01 is not None:
        raise ValueError(
            f"{scenario_path.name} is an Experiment 01 comparison scenario; run it "
            f"with `nanolab compare {scenario_path.name} --environment ENV`"
        )
    if (
        scenario.workflow != "soak"
        and scenario.recipe_profile is not None
        and is_multiarch_recipe(scenario.recipe_profile)
    ):
        require_recipe_environment(scenario, environment)
        if options.resume or options.keep or options.teardown:
            raise ValueError(
                "Multiarch validation requires automatic owned cleanup; "
                "--resume, --keep and --teardown are unsupported"
            )


def _check_workflow(
    scenario: ScenarioConfig, environment: EnvironmentConfig, options: RunOptions
) -> None:
    """Apply the rules of the workflows that own their whole lifecycle."""
    workflow = scenario.workflow
    validate_contract_options(scenario, environment, options)
    if workflow in ("idle-reactivation", "module-cost"):
        validate_paired_options(scenario, environment, options)
        if options.run_dir is not None:
            require_unused_run_dir(options.run_dir)
    elif workflow.startswith("one-shot-") and options.keep:
        # Sonata releases the run-owned topology; nothing could release it later.
        raise ValueError(
            "one-shot releases its run-owned topology; --keep is unsupported"
        )
    elif workflow == "soak":
        _check_soak(scenario, environment, options)
    elif workflow == "heap-analysis":
        validate_heap_options(environment, options)
        _require_tools("heap analysis", "docker", "k6")


def _check_soak(
    scenario: ScenarioConfig, environment: EnvironmentConfig, options: RunOptions
) -> None:
    check_soak_options(scenario, environment, options)
    if options.teardown:
        if options.keep or options.run_dir is None:
            raise ValueError("soak teardown requires --run-dir and cannot use --keep")
        return
    if options.run_dir is not None:
        require_unused_run_dir(options.run_dir)
    _require_tools(
        "soak", *(("docker",) if scenario.backend == "container" else ()), "k6"
    )


def _check_journal(workflow: str, options: RunOptions) -> None:
    """Require a journal to resume from, and refuse to write over one."""
    journal = options.run_dir / "workflow.jsonl" if options.run_dir else None
    if options.resume:
        if workflow not in JOURNALED_WORKFLOWS or options.keep or options.partial:
            raise ValueError("--resume requires a complete scenario without --keep")
        if journal is None or not journal.is_file():
            raise ValueError(
                "--resume requires --run-dir with a previous workflow.jsonl"
            )
    elif journal is not None and journal.exists():
        raise ValueError("Existing workflow journal. Choose a fresh --run-dir")


def default_run_dir(
    run_dir: Path | None, workflow: str, runs_dir: Path, *, recipe: bool = False
) -> Path | None:
    """Return where a run writes when the operator named no directory."""
    if run_dir is None and workflow == "module-cost":
        return Path("/data/module-cost") / f"run-{uuid4().hex}"
    if run_dir is None and workflow == "idle-reactivation":
        return runs_dir / f"idle-reactivation-{uuid4().hex}"
    if run_dir is None and workflow == "contract":
        return runs_dir / f"contract-{uuid4().hex}"
    if run_dir is None and workflow.startswith("one-shot-"):
        return runs_dir / f"one-shot-{uuid4().hex}"
    if run_dir is None and workflow == "soak":
        from nanolab.plans.soak import unique_soak_run_dir

        return unique_soak_run_dir(runs_dir)
    if run_dir is None and workflow == "heap-analysis":
        from nanolab.plans.heap_analysis import unique_heap_analysis_run_dir

        return unique_heap_analysis_run_dir(runs_dir)
    if run_dir is None and recipe and workflow in ("validate", "loadtest", "cli"):
        return runs_dir / f"recipe-{uuid4().hex}"
    if run_dir is None and workflow in ("loadtest", "offload-loadtest"):
        return runs_dir / f"{workflow}-{uuid4().hex}"
    return run_dir


def run_directory(
    scenario: ScenarioConfig, run_dir: Path | None, paths: ToolPaths
) -> Path | None:
    """Allocate the run's directory; refuse one that already holds evidence."""
    effective = default_run_dir(
        run_dir,
        scenario.workflow,
        paths.runs_dir,
        recipe=scenario.recipe_profile is not None,
    )
    if scenario.workflow in (*SEALED_WORKFLOWS, "contract") and effective is not None:
        try:
            require_unused_run_dir(effective)
        except ValueError as error:
            raise RunInputError(str(error)) from None
    return effective


def _build_run_workflow(
    *,
    scenario_config: ScenarioConfig,
    environment_config: EnvironmentConfig,
    control_plane_url: str | None,
    prometheus_url: str | None,
    effective_run_dir: Path | None,
    paths: ToolPaths,
    prepared_comparison: PreparedComparison | None = None,
    scenario_path: Path | None = None,
) -> SonataWorkflow:
    if prepared_comparison is not None:
        return cast(
            SonataWorkflow,
            build_scenario_workflow(
                scenario_config,
                environment_config,
                paths=paths,
                control_plane_url=control_plane_url,
                prometheus_url=prometheus_url or LOCAL_PROMETHEUS_URL,
                run_dir=effective_run_dir,
                prepared_comparison=prepared_comparison,
            ),
        )
    return cast(
        SonataWorkflow,
        build_scenario_workflow(
            scenario_config,
            environment_config,
            paths=paths,
            control_plane_url=control_plane_url,
            prometheus_url=prometheus_url or LOCAL_PROMETHEUS_URL,
            run_dir=effective_run_dir,
            **cast(
                _WorkflowArguments,
                (
                    {"scenario_path": scenario_path}
                    if scenario_config.workflow == "contract"
                    else {}
                ),
            ),
        ),
    )


def _run_selected_workflow(
    sonata_workflow: SonataWorkflow,
    *,
    selection: Selection,
    observers: tuple[WorkflowObserver, ...],
    journal_path: Path | None = None,
    resume: bool = False,
) -> None:
    if journal_path is not None:
        from nanolab.tasks.platform import VerifiedImageBuild

        if (
            journal_path.is_symlink()
            or resume != journal_path.is_file()
            or (resume and not journal_path.stat().st_size)
        ):
            raise RunInputError(
                "Use --resume with an existing journal or choose a fresh --run-dir"
            )
        verifiers = {}
        if resume:
            verifiers = {
                unit.task.reuse_key: unit.task.verify
                for unit in sonata_workflow.compile(select=selection).tasks
                if isinstance(unit.task, VerifiedImageBuild)
            }
        try:
            sonata_workflow.run(
                select=selection,
                observers=observers,
                journal=JournalConfig(journal_path),
                resume=resume,
                verifiers=verifiers,
            )
        except (
            AmbiguousTaskStateError,
            CorruptJournalError,
            UnsupportedJournalSchemaError,
            WorkflowTopologyMismatchError,
        ) as error:
            raise RunInputError(str(error)) from error
    elif resume:
        raise RunInputError("--resume requires an existing journal")
    elif observers:
        sonata_workflow.run(select=selection, observers=observers)
    else:
        sonata_workflow.run(select=selection)


def _print_offload_summary(run_dir: Path, say: Callable[[str], object]) -> None:
    path = run_dir / "offload-report.json"
    if not path.is_file():
        return
    report = json.loads(path.read_text(encoding="utf-8"))
    numbers = report.get("numbers")
    if isinstance(numbers, dict):
        say(
            format_offload_summary(
                {key: float(value) for key, value in numbers.items()}
            )
        )


def execute_workflow(
    *,  # NOSONAR (S107): keyword-only execution context
    sink: Any,
    scenario_config: ScenarioConfig,
    environment_config: EnvironmentConfig,
    paths: ToolPaths,
    resume: bool = False,
    keep: bool,
    control_plane_url: str | None,
    prometheus_url: str | None,
    effective_run_dir: Path | None,
    only: str | None,
    start: str | None,
    until: str | None,
    scenario: Path,
    prepared_comparison: PreparedComparison | None = None,
    provision: bool = True,
    say: Callable[[str], object] = print,
    on_plan: Callable[[Sequence[TaskDefinition]], None] | None = None,
) -> None:
    """Provision what the scenario needs, then build and run its workflow.

    A comparison passes `provision=False` and reuses the machines it already
    holds. `sink` is None when the caller has bound its own already.
    `on_plan` receives the actual selected task identities before execution.
    """
    # Command output routing (SubprocessShell._emit_output) reads the
    # same contextvar, so one bind covers the whole execution layer.
    with (
        bind_workflow_sink(sink) if sink is not None else nullcontext(),
        stages_held(),
    ):
        try:
            # Contract selectors include family names, resolved by the contract matrix.
            if scenario_config.workflow != "contract":
                require_supported_runtimes(tuple(scenario_config.functions))
            require_validation_inputs(
                scenario_config, environment_config, paths.nanofaas_root
            )
        except ValueError as error:
            raise RunInputError(str(error)) from None
        if scenario_config.workflow == "module-cost":
            from nanolab.plans.module_cost import require_module_inputs

            require_module_inputs(paths.nanofaas_root, effective_run_dir)
        provisioning = (
            provisioning_context(scenario_config, environment_config, paths, keep)
            if provision and scenario_config.workflow != "contract"
            else nullcontext()
        )
        with provisioning, ExitStack() as forwarding:
            control_plane_url, prometheus_url = forward_run_urls(
                scenario_config,
                environment_config,
                control_plane_url,
                prometheus_url,
                forwarding,
            )
            try:
                sonata_workflow = _build_run_workflow(
                    scenario_config=scenario_config,
                    environment_config=environment_config,
                    control_plane_url=control_plane_url,
                    prometheus_url=prometheus_url,
                    effective_run_dir=effective_run_dir,
                    paths=paths,
                    **cast(
                        _WorkflowArguments,
                        (
                            {"scenario_path": scenario}
                            if scenario_config.workflow == "contract"
                            else {}
                        ),
                    ),
                    **cast(
                        _ComparisonArguments,
                        (
                            {"prepared_comparison": prepared_comparison}
                            if prepared_comparison is not None
                            else {}
                        ),
                    ),
                )
            except ValueError as error:
                if paths.distribution is not None:
                    raise RunInputError(str(error)) from error
                raise
            sonata_workflow.keep = keep
            selection = Selection(only=only, start=start, until=until)
            observers = scenario_observers(scenario)
            journal_path = None
            if provision:
                directory = (
                    effective_run_dir
                    or paths.runs_dir / f"{scenario_config.workflow}-{uuid4().hex}"
                )
                journal_path = directory / "workflow.jsonl"
            one_shot_workflow_completed = False
            try:
                if on_plan is not None:
                    on_plan(
                        tuple(
                            TaskDefinition(unit.task_id, unit.task.title)
                            for unit in sonata_workflow.compile(select=selection).tasks
                        )
                    )
                _run_selected_workflow(
                    sonata_workflow,
                    selection=selection,
                    observers=observers,
                    journal_path=journal_path,
                    resume=resume,
                )
                if scenario_config.workflow == "contract":
                    from sonata_tasks.execution.bindings import (
                        RoleBoundCommandTaskExecutor,
                    )

                    from nanolab.plans.contract import finalize_contract_run

                    if effective_run_dir is None:
                        raise ValueError("contract requires a fresh run directory")
                    bindings, _ = build_role_bindings(environment_config)
                    marker = finalize_contract_run(
                        effective_run_dir,
                        executor=RoleBoundCommandTaskExecutor(bindings),
                    )
                    say(f"qualified contracts: {marker}")
                if (
                    scenario_config.workflow == "offload-loadtest"
                    and effective_run_dir is not None
                ):
                    _print_offload_summary(effective_run_dir, say)
                one_shot_workflow_completed = True
            except SelectionError as error:
                raise RunInputError(str(error)) from None
            finally:
                if (
                    scenario_config.workflow == "one-shot-experiment"
                    and effective_run_dir is not None
                ):
                    from nanolab.one_shot.report import render_campaign

                    # Report failures must not mask the original workflow error.
                    try:
                        render_campaign(
                            effective_run_dir,
                            workflow_completed=one_shot_workflow_completed,
                        )
                    except Exception as error:
                        print(f"one-shot report unavailable: {error}", file=sys.stderr)


def _write_run_metadata(
    run_dir: Path,
    *,
    status: str,
    error: str | None,
    started_at: datetime,
    scenario_path: Path,
    scenario: ScenarioConfig,
    environment_path: Path | None,
    environment: EnvironmentConfig,
    records: list[dict[str, object]],
    provenance: dict[str, object],
) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    metadata = {
        "schema_version": 1,
        "status": status,
        "error": error,
        "started_at": started_at.isoformat(),
        "ended_at": datetime.now(UTC).isoformat(),
        **provenance,
        "scenario": {
            "source": str(scenario_path),
            "config": scenario.model_dump(mode="json", by_alias=True),
        },
        "environment": {
            "source": str(environment_path) if environment_path else None,
            "config": environment.model_dump(mode="json", by_alias=True),
        },
        "tasks": records,
    }
    (run_dir / "run-metadata.json").write_text(
        json.dumps(metadata, indent=2), encoding="utf-8"
    )


def run_and_record(
    *,  # NOSONAR (S107): keyword-only execution context
    sink: Any,
    scenario_config: ScenarioConfig,
    environment_config: EnvironmentConfig,
    scenario_path: Path,
    environment_path: Path | None,
    paths: ToolPaths,
    resume: bool = False,
    keep: bool,
    run_dir: Path | None,
    control_plane_url: str | None = None,
    prometheus_url: str | None = None,
    only: str | None = None,
    start: str | None = None,
    until: str | None = None,
    say: Callable[[str], object] = print,
    on_plan: Callable[[Sequence[TaskDefinition]], None] | None = None,
) -> None:
    """Execute the run, seal a soak's verdict and write its run metadata.

    The verdict is sealed only after every release: a measured PASS whose
    builder or registry release then failed is not a PASS. The error is
    re-raised after both, so presentation decides how to report it.
    """
    started_at = datetime.now(UTC)
    if (
        paths.distribution is not None
        and (paths.nanofaas_root / "platform-revision").exists()
    ):
        from nanolab.tasks.distribution import profile_revision

        provenance: dict[str, object] = {
            "git_commit": profile_revision(paths.nanofaas_root),
            "git_dirty": None,
            "git_diff_sha256": None,
            "git_status": [],
        }
    else:
        provenance = git_provenance(paths.nanofaas_root)
    sealed = scenario_config.workflow in SEALED_WORKFLOWS and run_dir is not None
    # ponytail: a sink without task records (the TUI's) records no task table.
    records = getattr(sink, "records", [])

    def record(status: str, error: str | None) -> None:
        if run_dir is not None:
            _write_run_metadata(
                run_dir,
                status=status,
                error=error,
                started_at=started_at,
                scenario_path=scenario_path,
                scenario=scenario_config,
                environment_path=environment_path,
                environment=environment_config,
                records=records,
                provenance=provenance,
            )

    try:
        execute_workflow(
            sink=sink,
            scenario_config=scenario_config,
            environment_config=environment_config,
            paths=paths,
            keep=keep,
            control_plane_url=control_plane_url,
            prometheus_url=prometheus_url,
            effective_run_dir=run_dir,
            resume=resume,
            only=only,
            start=start,
            until=until,
            scenario=scenario_path,
            say=say,
            on_plan=on_plan,
        )
    except BaseException as exc:
        if (resume or paths.distribution is not None) and isinstance(
            exc, RunInputError
        ):
            raise
        if sealed:
            from nanolab.tasks.soak.workflow import finalize_soak_terminal

            assert run_dir is not None  # nosec B101 - narrowed by `sealed`
            try:
                finalize_soak_terminal(run_dir, exc)
            except Exception as terminal_error:
                exc.add_note(f"terminal receipt unavailable: {terminal_error}")
        # Best effort: a metadata write that fails must not mask the run's error.
        with suppress(OSError):
            record(
                soak_metadata_status(
                    run_dir, aborted=isinstance(exc, KeyboardInterrupt)
                )
                if sealed
                else "failed",
                str(exc),
            )
        raise
    if sealed:
        from nanolab.tasks.soak.workflow import finalize_soak_terminal

        assert run_dir is not None  # nosec B101 - narrowed by `sealed`
        finalize_soak_terminal(run_dir, None)
    record(soak_metadata_status(run_dir) if sealed else "passed", None)
