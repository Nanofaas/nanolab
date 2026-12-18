"""The product commands: run a scenario, plan it, and read the local catalogue.

Ties the scenario and environment configs to the plan builder and the Sonata
workflow runner. `run` provisions, executes and reports; `plan` renders the
compiled workflow without touching a machine; `list`, `workflow` and `inspect`
read the local scenario catalogue, and `doctor` checks the host's tools.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict, cast

import typer
from rich.console import Console
from rich.table import Table
from sonata_engine import (
    CompiledWorkflow,
    Selection,
    SelectionError,
    UnknownRetainedResourceError,
    release_retained,
)
from sonata_engine import Workflow as SonataWorkflow
from sonata_engine.journal import JournalConfig

from nanolab.application.execution import (
    build_role_bindings,
    resolve_loadtest_urls,
)
from nanolab.application.inputs import load_environment, load_scenario
from nanolab.application.run_options import (
    require_cli_endpoint,
    validate_contract_options,
    validate_scenario_environment,
)
from nanolab.application.vm_provider import (
    vm_request_for_role,
)
from nanolab.cli import diagnostics
from nanolab.cli.catalogue import environment_input, scenario_input
from nanolab.cli.catalogue import (
    workflow_catalog as workflow_catalog,
)
from nanolab.cli.progress import ConsoleProgressSink
from nanolab.cli.soak import install_soak_commands, soak_exit_code
from nanolab.config import EnvironmentConfig, ScenarioConfig
from nanolab.plans.dispatch import (
    LOCAL_PROMETHEUS_URL,
    build_scenario_workflow,
)
from nanolab.plans.release import (
    ReleaseRequest,
    build_release_request,
    build_release_workflow,
    release_journal_config,
)
from nanolab.release.environment import (
    ReleaseRunInProgressError,
    release_lock_path,
    release_run_lock,
)
from nanolab.release.resources import build_release_resources
from nanolab.release.tasks import versioned_release_run_dir
from nanolab.release.versioning import normalize_version
from nanolab.runner import (
    SEALED_WORKFLOWS,
    RunInputError,
    check_run,
    run_and_record,
    run_directory,
)
from nanolab.runner.soak import check_soak_options, terminal_status
from nanolab.tasks.provisioning.providers import provider_for
from nanolab.workspace.paths import ToolPaths, default_tool_paths, discover_tool_root

_JOURNAL_FILENAME = "sonata.jsonl"
_ENVIRONMENT_PROVIDERS = ("local", "multipass", "external", "azure", "proxmox")


class _WorkflowArguments(TypedDict, total=False):
    scenario_path: Path | None


def _teardown_release(
    scenario_config: ScenarioConfig,
    environment_config: EnvironmentConfig,
    run_dir: Path | None,
) -> None:
    """Give back what a `--keep` run held on to, without re-running anything.

    Deliberately skips `build_release_request`: that preflight wants a clean
    nanoFaaS tree, a matching prepared version, credential files and a non-empty
    image matrix. After a failed release the operator has usually dirtied the
    tree or moved the version on -- and the VMs still need closing. The journal
    already records what was retained and the values their releases need, so the
    version in the scenario is enough to find it.
    """
    if scenario_config.release is None:
        raise typer.BadParameter("--teardown requires a release scenario")
    paths = default_tool_paths()
    version = normalize_version(scenario_config.release.version)[0]
    release_dir = versioned_release_run_dir(
        run_dir or paths.runs_dir / "release", version
    )
    journal_paths = [release_dir / _JOURNAL_FILENAME]
    journal_paths.extend(
        path / _JOURNAL_FILENAME
        for path in sorted(release_dir.parent.glob(f"{release_dir.name}.superseded-*"))
        if (path / _JOURNAL_FILENAME).is_file()
    )
    journals = tuple(JournalConfig(path) for path in journal_paths if path.is_file())
    if not journals:
        typer.echo(f"nothing to tear down: no release journal at {journal_paths[0]}")
        return

    provider = provider_for(
        vm_request_for_role(environment_config, "stack"), paths.tool_root
    )
    resources = build_release_resources(
        environment_config,
        paths.nanofaas_root,
        provider,
        ledger=release_dir / "owned-vms",
    )
    by_title = {
        resource.title: resource for resource in (*resources.vms, resources.endpoints)
    }
    unknown: list[UnknownRetainedResourceError] = []
    released: list[str] = []
    with release_run_lock(release_lock_path(environment_config)):
        for journal in journals:
            try:
                released.extend(release_retained(by_title, journal))
            except UnknownRetainedResourceError as error:
                # Sonata releases everything it was given before reporting the rest,
                # and the rest is always in-VM state: buildx builders, the registry
                # tunnel, the staged source. Destroying the VMs above took them with
                # it, so this is a note, not a failure -- a teardown that exits
                # non-zero every time is a teardown nobody reads.
                unknown.append(error)
    for title in released:
        typer.echo(f"released: {title}")
    for error in unknown:
        typer.echo(f"note: {error}")
        typer.echo("those live inside the released VMs and went with them")
    if not released and not unknown:
        typer.echo("nothing to tear down: the journal records nothing still held")


def _supersede_release_run(release_dir: Path) -> Path | None:
    """Move a previous run aside so a fresh one starts clean, without erasing it.

    Rotating rather than deleting, because the journal never sits alone: the phase
    receipts the publication barriers read live beside it. Removing only the
    journal would leave those unattributed, and removing the directory would
    destroy the record of a failed release -- past the publish phases, the only
    local trace of what was pushed. Returns the new location, or None when there
    was nothing to move.
    """
    if not release_dir.is_dir() or not any(release_dir.iterdir()):
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    superseded = release_dir.with_name(f"{release_dir.name}.superseded-{stamp}")
    attempt = 1
    while superseded.exists():
        attempt += 1
        superseded = release_dir.with_name(
            f"{release_dir.name}.superseded-{stamp}-{attempt}"
        )
    release_dir.rename(superseded)
    return superseded


def _release_request(
    scenario_path: Path,
    environment_path: Path | None,
    release_config: Path | None,
    run_dir: Path | None,
    *,
    executable: bool,
    source_tree: Path,
) -> tuple[ReleaseRequest, object]:
    """Validate every local release input offline, then bind the VM provider."""
    if environment_path is None:
        raise typer.BadParameter("release workflow requires --environment")
    paths = default_tool_paths()
    try:
        request = build_release_request(
            repo_root=paths.tool_root,
            nanofaas_root=paths.nanofaas_root,
            scenario_path=scenario_path,
            environment_path=environment_path,
            release_config_path=release_config,
            run_dir=run_dir or paths.runs_dir / "release",
            performance_root=paths.nanofaas_root / "docs" / "performance",
            source_tree=source_tree,
            executable=executable,
        )
    except (ValueError, subprocess.CalledProcessError) as error:
        raise typer.BadParameter(str(error)) from None
    return request, provider_for(
        vm_request_for_role(request.environment, "stack"), request.repo_root
    )


@contextmanager
def _bad_parameter() -> Iterator[None]:
    """Report a failed option check as a usage error."""
    try:
        yield
    except ValueError as error:
        raise typer.BadParameter(str(error)) from None


def _require_direct_entry(scenario_config: ScenarioConfig, scenario: Path) -> None:
    """Refuse a scenario whose only entry point is `compare`, and name it."""
    if scenario_config.experiment_01 is not None:
        raise typer.BadParameter(
            f"{scenario.name} is an Experiment 01 comparison scenario; run it "
            f"with `nanolab compare {scenario.name} --environment ENV`"
        )


def _render_compiled(compiled: CompiledWorkflow) -> None:
    for compiled_task in compiled.tasks:
        typer.echo(f"{compiled_task.task_id}  {compiled_task.task.title}")


def _run_teardown(
    scenario_config: ScenarioConfig,
    environment_config: EnvironmentConfig,
    run_dir: Path | None,
    *,
    resume: bool,
    keep: bool,
    only: str | None,
    start: str | None,
    until: str | None,
    release_config: Path | None,
) -> None:
    if resume or keep or only or start or until:
        raise typer.BadParameter(
            "--teardown releases what a kept run held and runs nothing else; it "
            "cannot be combined with --resume, --keep, --only, --from or --until"
        )
    if release_config is not None:
        typer.echo("--teardown ignores --release-config; it releases resources only")
    try:
        _teardown_release(scenario_config, environment_config, run_dir)
    except ReleaseRunInProgressError as error:
        raise typer.BadParameter(str(error)) from None


def prepare_run(
    lifetime: ExitStack,
    *,
    release: bool,
    scenario: Path,
    environment: Path | None,
    release_config: Path | None,
    run_dir: Path | None,
    resume: bool,
    environment_config: EnvironmentConfig,
    effective_run_dir: Path | None,
) -> tuple[
    ConsoleProgressSink,
    Path | None,
    ReleaseRequest | None,
    object | None,
    JournalConfig | None,
]:
    """Enter the release lock and scratch tree, and make the console sink.

    Everything acquired here lives on `lifetime`; the caller closes it on every
    exit path, so a preflight rejection cannot leak the extracted tree.
    """
    release_request: ReleaseRequest | None = None
    release_provider: object | None = None
    release_journal: JournalConfig | None = None
    if release:
        lifetime.enter_context(release_run_lock(release_lock_path(environment_config)))
        source_tree = Path(
            lifetime.enter_context(
                tempfile.TemporaryDirectory(prefix="nanofaas-release-")
            )
        )
        release_request, release_provider = _release_request(
            scenario,
            environment,
            release_config,
            run_dir,
            executable=True,
            source_tree=source_tree,
        )
        release_journal = release_journal_config(release_request)
        # Evidence, receipts and metadata all live beside the journal, one
        # directory per prepared version -- never a reused `latest`.
        effective_run_dir = release_journal.path.parent
        if resume and not release_journal.path.is_file():
            # Outside the raised message on purpose: Rich hard-wraps a long
            # path inside its error box and splits it across the borders.
            typer.echo(f"no release journal at: {release_journal.path}")
            raise typer.BadParameter("--resume requires an existing release journal")
        if not resume:
            superseded = _supersede_release_run(effective_run_dir)
            if superseded is not None:
                typer.echo(f"previous release run moved aside: {superseded}")
    return (
        ConsoleProgressSink(),
        effective_run_dir,
        release_request,
        release_provider,
        release_journal,
    )


def _supports_distribution(
    config: ScenarioConfig, environment: EnvironmentConfig
) -> bool:
    return (
        config.workflow == "cli"
        and config.backend == "container"
        and environment.provider == "local"
    )


def validate_distribution_options(
    config: ScenarioConfig,
    environment: EnvironmentConfig,
    distribution: Path | None,
    cli_distribution: Path | None,
    profile_root: Path | None = None,
) -> None:
    """Reject invalid combinations before running or preparing resources."""
    if profile_root is not None and distribution is None:
        raise typer.BadParameter("--profile-root requires --distribution")
    if cli_distribution is not None and distribution is None:
        raise typer.BadParameter("--cli-distribution requires --distribution")
    if distribution is not None and not _supports_distribution(config, environment):
        raise typer.BadParameter(
            "--distribution requires a local container CLI scenario"
        )


def _scenario_paths(
    config: ScenarioConfig,
    environment: EnvironmentConfig,
    distribution: Path | None,
    cli_distribution: Path | None,
    profile_root: Path | None,
) -> ToolPaths:
    """Resolve operator inputs before preparing a run or compiling a plan."""
    try:
        if profile_root is not None:
            from nanolab.tasks.distribution import profile_revision

            profile_revision(profile_root)
            paths = ToolPaths.from_roots(profile_root, discover_tool_root())
        else:
            paths = default_tool_paths()
    except ValueError as error:
        raise typer.BadParameter(str(error)) from None
    except RuntimeError as error:
        message = str(error)
        if _supports_distribution(config, environment):
            message += (
                ". For prebuilt Java or Rust, set NANOFAAS_ROOT to the platform "
                "checkout and pass --distribution PATH."
            )
        raise typer.BadParameter(message) from None
    if distribution is None:
        root = paths.nanofaas_root
        if (
            _supports_distribution(config, environment)
            and (root / "bom.yaml").is_file()
            and (root / "recipes/cli-contract-java.yaml").is_file()
        ):
            raise typer.BadParameter(
                "NANOFAAS_ROOT points to the platform checkout. "
                "Pass --distribution PATH to select a built CLI profile."
            )
        return paths
    return replace(paths, distribution=distribution, cli_distribution=cli_distribution)


def install_product_commands(
    app: typer.Typer,
) -> None:  # NOSONAR (S3776): nested typer commands own their teardown/error lifecycle
    """Register the product commands on `app`.

    Those are `run`, `plan`, `list`, `workflow`, `inspect` and `doctor`.
    """
    install_soak_commands(app)

    @app.command("run")
    # Typer's documented parameter API takes the spec as the default; ruff flags
    # only the Path parameters, and nothing mutable is shared between calls.
    def run_command(
        scenario: Path = typer.Argument(..., callback=scenario_input),  # noqa: B008
        environment: Path | None = typer.Option(  # noqa: B008
            None, "--environment", callback=environment_input
        ),
        keep: bool = typer.Option(False, "--keep"),
        teardown: bool = typer.Option(
            False,
            "--teardown",
            help="Release what a --keep run held on to, then exit. Runs no workflow.",
        ),
        resume: bool = typer.Option(False, "--resume"),
        only: str | None = typer.Option(
            None,
            "--only",
            help=(
                "Run a single task by title slug "
                "(e.g. list-functions) and do not run their prerequisites for you."
            ),
        ),
        start: str | None = typer.Option(
            None,
            "--from",
            help="Start from this task, inclusive. Same addressing as --only.",
        ),
        until: str | None = typer.Option(
            None,
            "--until",
            help="Stop after this task, inclusive. Same addressing as --only.",
        ),
        control_plane_url: str | None = typer.Option(None, "--control-plane-url"),
        prometheus_url: str | None = typer.Option(None, "--prometheus-url"),
        run_dir: Path | None = typer.Option(  # noqa: B008
            None,
            "--run-dir",
            help=(
                "Where results are written. A release treats this as a root and "
                "writes each run under releases/<version>/."
            ),
        ),
        profile_root: Path | None = typer.Option(  # noqa: B008
            None,
            "--profile-root",
            exists=True,
            file_okay=False,
            resolve_path=True,
            help="Trusted platform metadata directory for --distribution",
        ),
        distribution: Path | None = typer.Option(  # noqa: B008
            None, "--distribution", exists=True, dir_okay=False, resolve_path=True
        ),
        cli_distribution: Path | None = typer.Option(  # noqa: B008
            None, "--cli-distribution", exists=True, dir_okay=False, resolve_path=True
        ),
        release_config: Path | None = typer.Option(  # noqa: B008
            None, "--release-config", exists=True
        ),
    ) -> None:
        scenario_config = load_scenario(scenario)
        environment_config = load_environment(environment)
        validate_distribution_options(
            scenario_config,
            environment_config,
            distribution,
            cli_distribution,
            profile_root,
        )
        with _bad_parameter():
            check_run(
                scenario_config,
                environment_config,
                scenario_path=scenario,
                environment_path=environment,
                keep=keep,
                resume=resume,
                teardown=teardown,
                only=only,
                start=start,
                until=until,
                control_plane_url=control_plane_url,
                prometheus_url=prometheus_url,
                run_dir=run_dir,
                release_config=release_config,
            )
        if teardown and scenario_config.workflow == "soak":
            from nanolab.plans.soak import teardown_soak_run

            assert run_dir is not None  # nosec B101 - check_run requires it
            bindings, _fetcher = build_role_bindings(environment_config)
            teardown_soak_run(
                scenario_config,
                environment_config,
                bindings,
                run_dir=run_dir,
                repo_root=default_tool_paths().nanofaas_root,
                tool_root=default_tool_paths().tool_root,
            ).run()
            return
        if teardown:
            _run_teardown(
                scenario_config,
                environment_config,
                run_dir,
                resume=resume,
                keep=keep,
                only=only,
                start=start,
                until=until,
                release_config=release_config,
            )
            return
        paths = _scenario_paths(
            scenario_config,
            environment_config,
            distribution,
            cli_distribution,
            profile_root,
        )
        with _bad_parameter():
            effective_run_dir = run_directory(scenario_config, run_dir, paths)
        # The extracted tree is throwaway but held for the whole release run.
        # A preflight rejection here closes it without writing run metadata.
        lifetime = ExitStack()
        try:
            (
                sink,
                effective_run_dir,
                release_request,
                release_provider,
                release_journal,
            ) = prepare_run(
                lifetime,
                release=scenario_config.workflow == "release",
                scenario=scenario,
                environment=environment,
                release_config=release_config,
                run_dir=run_dir,
                resume=resume,
                environment_config=environment_config,
                effective_run_dir=effective_run_dir,
            )
        except ReleaseRunInProgressError as error:
            lifetime.close()
            raise typer.BadParameter(str(error)) from None
        except BaseException:
            lifetime.close()
            raise
        sealed = scenario_config.workflow in SEALED_WORKFLOWS
        try:
            run_and_record(
                sink=sink,
                scenario_config=scenario_config,
                environment_config=environment_config,
                scenario_path=scenario,
                environment_path=environment,
                paths=paths,
                keep=keep,
                run_dir=effective_run_dir,
                control_plane_url=control_plane_url,
                prometheus_url=prometheus_url,
                only=only,
                start=start,
                until=until,
                release_request=release_request,
                release_provider=release_provider,
                release_journal=release_journal,
                resume=resume,
                say=typer.echo,
            )
        except (ReleaseRunInProgressError, RunInputError) as error:
            raise typer.BadParameter(str(error)) from None
        except BaseException as exc:
            if sealed:
                status = (
                    "ABORTED"
                    if isinstance(exc, KeyboardInterrupt)
                    else terminal_status(effective_run_dir)
                )
                typer.echo(f"{status}: {exc}", err=True)
                raise typer.Exit(soak_exit_code(status)) from exc
            raise
        else:
            if sealed:
                status = terminal_status(effective_run_dir)
                typer.echo(f"{status}: {effective_run_dir}")
                if status != "PASS":
                    raise typer.Exit(soak_exit_code(status))
        finally:
            lifetime.close()

    @app.command("plan")
    # See run_command: typer's parameter API, no shared mutable default.
    def plan_command(
        scenario: Path = typer.Argument(..., callback=scenario_input),  # noqa: B008
        environment: Path | None = typer.Option(  # noqa: B008
            None, "--environment", callback=environment_input
        ),
        only: str | None = typer.Option(
            None,
            "--only",
            help=(
                "Run a single task by title slug "
                "(e.g. list-functions) and do not run their prerequisites for you."
            ),
        ),
        start: str | None = typer.Option(
            None,
            "--from",
            help="Start from this task, inclusive. Same addressing as --only.",
        ),
        until: str | None = typer.Option(
            None,
            "--until",
            help="Stop after this task, inclusive. Same addressing as --only.",
        ),
        control_plane_url: str | None = typer.Option(None, "--control-plane-url"),
        prometheus_url: str | None = typer.Option(None, "--prometheus-url"),
        run_dir: Path | None = typer.Option(  # noqa: B008
            None,
            "--run-dir",
            help=(
                "Where results are written. A release treats this as a root and "
                "writes each run under releases/<version>/."
            ),
        ),
        profile_root: Path | None = typer.Option(  # noqa: B008
            None,
            "--profile-root",
            exists=True,
            file_okay=False,
            resolve_path=True,
            help="Trusted platform metadata directory for --distribution",
        ),
        distribution: Path | None = typer.Option(  # noqa: B008
            None, "--distribution", exists=True, dir_okay=False, resolve_path=True
        ),
        cli_distribution: Path | None = typer.Option(  # noqa: B008
            None, "--cli-distribution", exists=True, dir_okay=False, resolve_path=True
        ),
        release_config: Path | None = typer.Option(  # noqa: B008
            None, "--release-config", exists=True
        ),
    ) -> None:
        scenario_config = load_scenario(scenario)
        _require_direct_entry(scenario_config, scenario)
        environment_config = load_environment(environment)
        validate_distribution_options(
            scenario_config,
            environment_config,
            distribution,
            cli_distribution,
            profile_root,
        )
        with _bad_parameter():
            validate_contract_options(
                scenario_config,
                environment_config,
                only=only,
                start=start,
                until=until,
                control_plane_url=control_plane_url,
                prometheus_url=prometheus_url,
                release_config=release_config,
            )
        with _bad_parameter():
            validate_scenario_environment(scenario_config, environment_config)
        if scenario_config.workflow in ("idle-reactivation", "module-cost"):
            from nanolab.config.module_cost import require_module_environment
            from nanolab.plans.idle_reactivation import require_idle_environment

            with _bad_parameter():
                if scenario_config.workflow == "module-cost":
                    require_module_environment(environment_config)
                    if control_plane_url is not None or prometheus_url is not None:
                        raise ValueError("module-cost owns its endpoints")
                else:
                    require_idle_environment(environment_config)
                if only or start or until:
                    raise ValueError(
                        f"{scenario_config.workflow} requires a complete uninterrupted "
                        "paired plan"
                    )
        if scenario_config.workflow == "soak":
            with _bad_parameter():
                check_soak_options(
                    scenario_config,
                    environment_config,
                    resume=False,
                    only=only,
                    start=start,
                    until=until,
                    keep=False,
                    teardown=False,
                    external_urls=control_plane_url is not None
                    or prometheus_url is not None,
                )
        if scenario_config.workflow == "heap-analysis":
            try:
                if only or start or until:
                    raise ValueError(
                        "heap analysis requires its complete uninterrupted "
                        "lifecycle; partial selection is unsupported"
                    )
                if environment_config.provider != "local":
                    raise ValueError(
                        "heap analysis currently requires a local container environment"
                    )
                if control_plane_url is not None or prometheus_url is not None:
                    raise ValueError(
                        "heap analysis owns its endpoints; external URL "
                        "overrides are unsupported"
                    )
            except ValueError as error:
                raise typer.BadParameter(str(error)) from None
        with _bad_parameter():
            require_cli_endpoint(scenario_config, environment_config, control_plane_url)
        if scenario_config.workflow in ("loadtest", "idle-reactivation", "module-cost"):
            control_plane_url, prometheus_url = resolve_loadtest_urls(
                environment_config,
                backend=scenario_config.backend or "k8s",
                control_plane_url=control_plane_url,
                prometheus_url=prometheus_url,
                dry_run=True,
            )
        if scenario_config.workflow == "release":
            with tempfile.TemporaryDirectory(prefix="nanofaas-plan-") as source_tree:
                request, provider = _release_request(
                    scenario,
                    environment,
                    release_config,
                    run_dir,
                    executable=False,
                    source_tree=Path(source_tree),
                )
                sonata_workflow = build_release_workflow(request, provider=provider)
                try:
                    compiled = sonata_workflow.compile(
                        select=Selection(only=only, start=start, until=until)
                    )
                except SelectionError as error:
                    raise typer.BadParameter(str(error)) from None
            _render_compiled(compiled)
            return
        try:
            planned = build_scenario_workflow(
                scenario_config,
                environment_config,
                paths=_scenario_paths(
                    scenario_config,
                    environment_config,
                    distribution,
                    cli_distribution,
                    profile_root,
                ),
                control_plane_url=control_plane_url,
                prometheus_url=prometheus_url or LOCAL_PROMETHEUS_URL,
                run_dir=run_dir,
                dry_run=True,
                **cast(
                    _WorkflowArguments,
                    (
                        {"scenario_path": scenario}
                        if scenario_config.workflow == "contract"
                        else {}
                    ),
                ),
            )
        except (FileNotFoundError, ValueError) as error:
            # A missing or invalid operator input, named; not a traceback.
            raise typer.BadParameter(str(error)) from None
        sonata_workflow = cast(SonataWorkflow, planned)
        try:
            compiled = sonata_workflow.compile(
                select=Selection(only=only, start=start, until=until)
            )
        except SelectionError as error:
            raise typer.BadParameter(str(error)) from None
        _render_compiled(compiled)

    @app.command("list")
    def list_command() -> None:
        for path in sorted((discover_tool_root() / "scenarios").glob("*.yaml")):
            typer.echo(path)

    @app.command("workflow")
    @app.command("workflows")
    def workflows_command() -> None:
        scenarios_dir = discover_tool_root() / "scenarios"
        table = Table(title="Nanolab workflows")
        table.add_column("Workflow", style="cyan", no_wrap=True)
        table.add_column("Scenarios", no_wrap=True)
        table.add_column("Environments", no_wrap=True)
        for workflow, rows in workflow_catalog(scenarios_dir).items():
            for index, (scenario, environments) in enumerate(rows):
                table.add_row(
                    workflow if index == 0 else "", scenario, ", ".join(environments)
                )
        Console(width=240).print(table)

    @app.command("inspect")
    # See run_command: typer's parameter API, no shared mutable default.
    def inspect_command(
        scenario: Path = typer.Argument(..., callback=scenario_input),  # noqa: B008
    ) -> None:
        typer.echo(
            json.dumps(
                load_scenario(scenario).model_dump(by_alias=True, mode="json"), indent=2
            )
        )

    @app.command("doctor")
    def doctor_command() -> None:
        missing = diagnostics.missing_executables()
        if missing:
            raise typer.BadParameter(f"missing executables: {', '.join(missing)}")
        typer.echo("ok")
