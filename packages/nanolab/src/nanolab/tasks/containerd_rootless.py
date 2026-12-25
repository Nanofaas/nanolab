"""Per-run rootless containerd resources used by the scenario plans."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from sonata_engine import Resource, TaskInputs
from sonata_tasks.command import CommandTask
from sonata_tasks.compensation import compensated_resource
from sonata_tasks.execution.bindings import CommandTaskExecutor

from nanolab.config.environment import EnvironmentConfig
from nanolab.core.execution import ExecutionRole
from nanolab.tasks.recipes.workflow import RecipeDistribution
from nanolab.tasks.resource_tasks import call
from nanolab.workspace.paths import bundled_assets_root, platform_root


@dataclass(frozen=True, slots=True)
class RootlessRun:
    """The one test-owned runtime identified by its unique run token."""

    run_id: str
    repo_root: Path
    script: Path
    platform: Path | None = None


def run_for_environment(
    repo_root: Path,
    environment: EnvironmentConfig | None,
) -> RootlessRun:
    """Resolve absolute paths on the machine running the rootless daemon.

    The script is the one bundled in this package, so there is no tool root to
    take: a checkout and an installed wheel resolve it the same way.
    """
    platform = platform_root(repo_root)
    if environment is not None and environment.provider != "local":
        home = Path(environment.target("stack").remote_home)
        return RootlessRun(
            uuid4().hex[:12],
            home / "nanofaas",
            home / "nanolab-assets/containerd-rootless/session.sh",
            home / ("nanolab-platform" if platform != repo_root else "nanofaas"),
        )
    return RootlessRun(
        uuid4().hex[:12],
        repo_root,
        bundled_assets_root() / "containerd-rootless/session.sh",
        platform,
    )


def _resource(
    run: RootlessRun,
    *,
    name: str,
    start: str,
    stop: str,
    executor: CommandTaskExecutor,
    role: ExecutionRole,
    requires: tuple[Resource[Any], ...] = (),
    start_args: tuple[str, ...] = (),
    start_env: tuple[str, ...] = (),
    distribution: Resource[RecipeDistribution] | None = None,
) -> Resource[RootlessRun]:
    if distribution is not None and distribution not in requires:
        requires = (*requires, distribution)
    release = CommandTask(
        title=f"Stop {name}",
        argv=("bash", str(run.script), stop, run.run_id, str(run.repo_root)),
        executor=executor,
        role=role,
    )

    def start_run(inputs: TaskInputs) -> RootlessRun:
        args = start_args
        if distribution is not None:
            digest = inputs.resource(distribution).report_sha256
            if not digest:
                raise ValueError("Missing verified distribution digest")
            args = (digest,)
        CommandTask(
            title=f"Start {name}",
            argv=(
                *(("env", *start_env) if start_env else ()),
                "bash",
                str(run.script),
                start,
                run.run_id,
                str(run.repo_root),
                *args,
            ),
            executor=executor,
            role=role,
        ).run(inputs)
        return run

    title = f"Acquire {name}"
    return compensated_resource(
        title=title,
        acquire=call(title, start_run),
        compensate=call(f"Compensate {title}", release.run),
        requires=requires,
    )


def registry_resource(
    run: RootlessRun,
    *,
    executor: CommandTaskExecutor,
    role: ExecutionRole,
    requires: tuple[Resource[Any], ...] = (),
) -> Resource[RootlessRun]:
    """Start and later remove the registry and port owned by one run."""
    return _resource(
        run,
        name="rootless containerd test registry",
        start="registry-start",
        stop="registry-stop",
        executor=executor,
        role=role,
        requires=requires,
    )


def control_plane_resource(
    run: RootlessRun,
    *,
    executor: CommandTaskExecutor,
    role: ExecutionRole,
    requires: tuple[Resource[Any], ...] = (),
    cpuset_cores: int = 0,
    budget: str = "",
    mode: str | None = None,
    artifact: Path | None = None,
    cpu: float | None = None,
    memory_bytes: int | None = None,
    metrics_profile: str | None = None,
    admin_runtime_config: bool = False,
    distribution: Resource[RecipeDistribution] | None = None,
) -> Resource[RootlessRun]:
    """Start and later stop the control-plane unit and owned publications."""
    if distribution is not None and (
        mode
        or artifact
        or cpu is not None
        or memory_bytes is not None
        or cpuset_cores
        or budget
    ):
        raise ValueError("Platform validation cannot apply soak options")
    if artifact is not None and (
        not artifact.is_absolute()
        or mode not in {"jvm", "native"}
        or cpu is None
        or cpu <= 0
        or memory_bytes is None
        or memory_bytes <= 0
    ):
        raise ValueError(
            "soak control plane requires absolute artifact and positive limits"
        )
    extra = (
        (mode, str(artifact), str(cpu), str(memory_bytes))
        if artifact is not None
        and mode is not None
        and cpu is not None
        and memory_bytes is not None
        else ()
    )
    env = []
    if distribution is None and run.platform is not None:
        env.append(f"NANOFAAS_PLATFORM_ROOT={run.platform}")
    if metrics_profile:
        env.append(f"NANOFAAS_METRICS_PROFILE={metrics_profile}")
    if admin_runtime_config:
        env.append("NANOFAAS_ADMIN_RUNTIMECONFIG_ENABLED=true")
    return _resource(
        run,
        name="rootless containerd test runtime",
        start="control-start-distribution"
        if distribution is not None
        else "control-start",
        distribution=distribution,
        stop="control-stop",
        executor=executor,
        role=role,
        requires=requires,
        start_args=(str(cpuset_cores), budget, *extra),
        start_env=tuple(env),
    )


def prometheus_resource(
    run: RootlessRun,
    *,
    executor: CommandTaskExecutor,
    role: ExecutionRole,
    requires: tuple[Resource[Any], ...] = (),
) -> Resource[RootlessRun]:
    """Collect the same control-plane series as the existing load workloads."""
    return _resource(
        run,
        name="rootless Prometheus",
        start="prometheus-start",
        stop="prometheus-stop",
        executor=executor,
        role=role,
        requires=requires,
    )
