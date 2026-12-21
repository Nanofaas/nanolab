"""Build the offload-load-test workflow: an edge cluster that sheds to a cloud.

Two control planes run at once — a stack-role edge with a one-slot function
queue, and a cloud-role cluster that absorbs the overflow — driven by the
`offload-mixed` k6 script. The run ends by checking that every request the edge
reports offloading also arrives and succeeds on the cloud, so the summary is a
conservation proof rather than a throughput number.
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, cast

from multipass_vm_sdk import MultipassClient
from sonata_engine import Steps, Workflow
from sonata_tasks.command import CommandTask
from sonata_tasks.execution.bindings import RoleBindings, RoleBoundCommandTaskExecutor
from sonata_tasks.execution.models import CommandOptions
from sonata_tasks.execution.ports import CommandTaskExecutor
from sonata_tasks.registry import docker_registry_resource
from sonata_tasks.tasks.models import CommandTaskSpec
from sonata_tasks.vm.multipass import resolve_connection_host

from nanolab.application.functions import resolve_function, sonata_function
from nanolab.application.vm_provider import vm_request_for_role
from nanolab.config.environment import EnvironmentConfig, require_offload_environment
from nanolab.config.scenario import ScenarioConfig
from nanolab.core.deployment import CONTROL_PLANE_NODE_PORT, REGISTRY_CONTAINER_NAME
from nanolab.plans.loadtest import prepare_run_directory_argv
from nanolab.plans.validate import recipe_run_tag
from nanolab.tasks.components.helm import control_plane_helm_values, helm_set_args
from nanolab.tasks.compose import (
    DockerComposeProject,
    compose_endpoints_lock,
    docker_compose_resource,
)
from nanolab.tasks.diagnostics import collect_control_plane_log
from nanolab.tasks.k6 import K6Task
from nanolab.tasks.loadtest import RunK6Task, SideCommandTask
from nanolab.tasks.loadtest.models import K6Config
from nanolab.tasks.loadtest.offload_conservation import evaluate_conservation
from nanolab.tasks.loadtest.ports import RemoteFileFetcher
from nanolab.tasks.loadtest.tasks import FetchVmResults
from nanolab.tasks.offload_loadtest import (
    EvaluateConservationTask,
    OffloadLoadtestRequest,
    build_offload_loadtest_workflow,
)
from nanolab.tasks.platform import PlatformFunction, PlatformRequest
from nanolab.tasks.provisioning.providers import command_provider_for
from nanolab.tasks.vm.models import VmRequest, vm_remote_home
from nanolab.workspace.paths import bundled_assets_root
from nanolab.workspace.provenance import source_fingerprint

_ACTUATOR_PORT = 30081
_CONTROL_PLANE_PORT = CONTROL_PLANE_NODE_PORT
_LOCAL_EDGE_CONTROL_PLANE_PORT = 8080
_LOCAL_CLOUD_CONTROL_PLANE_PORT = 19090
_LOCAL_EDGE_ACTUATOR_PORT = 8081
_LOCAL_CLOUD_ACTUATOR_PORT = 19091
# The edge has a one-slot queue in this scenario, so this rate reliably creates
# pressure while the cloud's larger function budget absorbs the overflow.
_OFFLOADABLE_RATE = "100"
_CONTROL_RATE = "20"
_K6_DURATION = "60s"

Role = Literal["stack", "cloud"]


def _role_host(environment: EnvironmentConfig, role: Role, *, dry_run: bool) -> str:
    target = environment.target(role)
    if environment.provider == "local":
        return "127.0.0.1"
    provider_name = environment.role_provider(role)
    if provider_name == "multipass":
        return resolve_connection_host(
            VmRequest(lifecycle="multipass", name=target.name),
            MultipassClient(),
            dry_run=dry_run,
        )
    if target.host:
        return target.host
    if provider_name == "azure":
        request = vm_request_for_role(environment, role)
        if dry_run:
            return f"{request.name}.internal"
        return command_provider_for(request, Path.cwd()).connection_host(request)  # pyright: ignore[reportAttributeAccessIssue]
    raise ValueError(f"{environment.provider} {role} requires a host or explicit URLs")


def _fetch_text(url: str, *, timeout: float = 10.0) -> str:
    # A bare `url` arrives here as a parameter, so the scheme is pinned rather
    # than assumed: urlopen would otherwise accept file:/ and custom schemes.
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"only http(s) URLs can be fetched, got {url!r}")
    # Bandit's B310 is a call-site blacklist: it reports every urlopen call
    # whether or not the argument is guarded, so the nosec stays even with the
    # check above. Both callers pass this module's actuator Prometheus URLs.
    with urllib.request.urlopen(url, timeout=timeout) as response:  # nosec B310
        return response.read().decode("utf-8")


def format_offload_summary(numbers: dict[str, float]) -> str:
    """Render the offload summary table shown at the end of a run.

    Each row pairs a metric from `numbers` with a note that appears only when
    the run offloaded nothing, where the absence itself is the finding.
    """
    no_offloads = numbers["k6_offloaded_requests"] == 0
    rows = (
        ("k6_offloadable_requests", ""),
        (
            "edge_function_success_offloadable",
            "Edge served all requests." if no_offloads else "",
        ),
        ("k6_offloaded_requests", ""),
        (
            "edge_offload_total",
            "Edge did not offload any requests." if no_offloads else "",
        ),
        (
            "cloud_function_success_offloadable",
            "Cloud did not process any offloaded requests." if no_offloads else "",
        ),
    )
    width = max(len(label) for label, _ in rows)
    return "\n".join(
        ["Offload load-test summary"]
        + [
            f"{label + ':':<{width + 2}} "
            f"{numbers[label]:g}{'  ' + note if note else ''}"
            for label, note in rows
        ]
    )


@dataclass
class EvaluateOffloadConservation:
    """Check one run's conservation and persist the report it produces.

    Reads the k6 summary beside whichever host ran the load, plus both
    clusters' Prometheus endpoints, and asks `evaluate_conservation` whether
    the traffic the edge shed actually arrived at the cloud. The verdict is
    written to `output_path` as `offload-report.json`.
    """

    task_id: str
    title: str
    k6_summary_path: Path
    edge_metrics_url: str
    cloud_metrics_url: str
    offloadable: str
    control: str
    output_path: Path
    executor: CommandTaskExecutor | None = None

    def run(self) -> dict[str, object]:
        """Evaluate conservation and write the run's offload report.

        A failed check raises `RuntimeError` with the failed assertions joined,
        rather than returning a verdict: a run whose offloads are unaccounted
        for must not report a passing summary.
        """
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        metrics: dict[str, str] = {}
        failures = []
        for label, role, url in (
            ("edge", "stack", self.edge_metrics_url),
            ("cloud", "cloud", self.cloud_metrics_url),
        ):
            try:
                if self.executor is None:
                    text = _fetch_text(url)
                else:
                    result = self.executor.run(
                        CommandTaskSpec(
                            task_id=f"offload.metrics.{label}",
                            summary=f"Capture {label} metrics",
                            argv=(
                                "curl",
                                "--fail",
                                "--silent",
                                "--show-error",
                                "--max-time",
                                "10",
                                f"http://127.0.0.1:{_ACTUATOR_PORT}/actuator/prometheus",
                            ),
                            role=role,
                        )
                    )
                    if result.return_code:
                        raise RuntimeError(
                            result.stderr or f"{label} metrics scrape failed"
                        )
                    text = result.stdout
                (self.output_path.parent / f"metrics-{label}.prom").write_text(
                    text, encoding="utf-8"
                )
                metrics[label] = text
            except Exception as error:
                (self.output_path.parent / f"metrics-{label}.error.txt").write_text(
                    str(error), encoding="utf-8"
                )
                failures.append(f"{label}: {error}")
        if failures:
            raise RuntimeError("; ".join(failures))
        k6_summary = json.loads(self.k6_summary_path.read_text(encoding="utf-8"))
        report = evaluate_conservation(
            k6_summary=k6_summary,
            edge_metrics=metrics["edge"],
            cloud_metrics=metrics["cloud"],
            offloadable=self.offloadable,
            control=self.control,
        )
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.output_path.write_text(
            json.dumps(
                {
                    "passed": report.passed,
                    "failures": list(report.failures),
                    "numbers": report.numbers,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        if not report.passed:
            raise RuntimeError(
                "offload conservation check failed: " + "; ".join(report.failures)
            )
        return {"passed": report.passed}


def _offload_target(values: dict[str, str], target_url: str) -> dict[str, str]:
    """Tell the edge's control plane where to offload to.

    The chart takes extra environment as an indexed list, so the entry goes
    after whatever `control_plane_helm_values` already put there — appending at
    a fixed index would overwrite one of them.
    """
    used = [
        int(key.split("[", 1)[1].split("]", 1)[0])
        for key in values
        if key.startswith("controlPlane.extraEnv[")
    ]
    index = max(used) + 1 if used else 0
    return {
        **values,
        f"controlPlane.extraEnv[{index}].name": "NANOFAAS_OFFLOAD_TARGETURL",
        f"controlPlane.extraEnv[{index}].value": target_url,
    }


def _platform(
    functions: tuple[PlatformFunction, ...],
    *,
    label: str,
    role: Literal["stack", "cloud"],
    build: str,
    repo_root: Path,
    backend: Literal["container", "k8s"],
    offload_target: str | None = None,
) -> PlatformRequest:
    request = PlatformRequest(
        backend=backend,
        build=build,  # pyright: ignore[reportArgumentType]
        functions=functions,
        additional_modules=("offload", "sync-queue"),
        source_fingerprint=source_fingerprint(repo_root),
        execution_role=role,
        label=label,
        build_control_plane=backend == "k8s",
        push_function_images=backend == "container",
    )
    if backend == "container":
        return request
    values = control_plane_helm_values(
        namespace=request.namespace,
        control_plane_image=request.control_plane_image_reference(),
        expose_node_port=True,
        metrics_profile="advanced",
        sync_queue_max_depth=1 if offload_target is not None else None,
    )
    if offload_target is not None:
        values = _offload_target(values, offload_target)
    helm_args: tuple[str, ...] = helm_set_args(values)
    return cast(PlatformRequest, replace(request, helm_values=helm_args))


def _http_endpoint(host: str, port: int) -> str:
    return f"http://{host}:{port}"  # NOSONAR (S5332): internal control-plane endpoint


def _platform_endpoints(
    environment: EnvironmentConfig, edge_host: str, cloud_host: str
) -> tuple[bool, str, str, Literal["container", "k8s"]]:
    if environment.provider == "local":
        return (
            True,
            _http_endpoint(edge_host, _LOCAL_EDGE_CONTROL_PLANE_PORT),
            _http_endpoint(cloud_host, _LOCAL_CLOUD_CONTROL_PLANE_PORT),
            "container",
        )
    return (
        False,
        _http_endpoint(edge_host, _CONTROL_PLANE_PORT),
        _http_endpoint(cloud_host, _CONTROL_PLANE_PORT),
        "k8s",
    )


def _local_requirements(
    *, local: bool, bindings: RoleBindings, root: Path
) -> tuple[Any, ...]:
    requirements: tuple[Any, ...] = ()
    if not local:
        return requirements
    endpoints = compose_endpoints_lock(
        executor=RoleBoundCommandTaskExecutor(bindings), role="host"
    )
    registry = docker_registry_resource(
        executor=RoleBoundCommandTaskExecutor(bindings),
        role="host",
        container=REGISTRY_CONTAINER_NAME,
        requires=(endpoints,),
    )
    compose = docker_compose_resource(
        DockerComposeProject(
            name="nanofaas-offload-loadtest",
            file=bundled_assets_root() / "compose/offload-loadtest.yaml",
            env={"NANOFAAS_JAVA_ROOT": str(root.resolve())},
            ready_url="http://127.0.0.1:8081/actuator/health/readiness",
        ),
        executor=RoleBoundCommandTaskExecutor(bindings),
        cwd=root,
        requires=(registry,),
        endpoints=endpoints,
    )
    return (registry, compose)


def _loadtest_paths(
    environment: EnvironmentConfig,
    *,
    remote: bool,
    role: Literal["stack", "loadgen"],
    run_dir: Path,
    tool_root: Path | None,
) -> tuple[Path, Path]:
    if remote:
        home = vm_remote_home(vm_request_for_role(environment, role))
        return (
            Path(home) / "nanolab-assets/k6/offload-mixed.js",
            Path(home)
            / "nanofaas-loadtest"
            / recipe_run_tag(run_dir)
            / "k6-summary.json",
        )
    return bundled_assets_root() / "k6/offload-mixed.js", run_dir / "k6-summary.json"


def _append_result_collection_steps(
    steps: list[Any],
    *,
    local: bool,
    remote: bool,
    fetcher: RemoteFileFetcher | None,
    summary_path: Path,
    run_dir: Path,
    request: OffloadLoadtestRequest,
    executor: RoleBoundCommandTaskExecutor,
) -> Path:
    local_summary_path = summary_path
    if remote:
        if fetcher is None:
            raise ValueError("fetcher is required to retrieve remote k6 results")
        local_summary_path = run_dir / summary_path.name

    if local:
        return local_summary_path
    platform_roles: tuple[tuple[str, PlatformRequest, Role], ...] = (
        ("edge", request.edge, "stack"),
        ("cloud", request.cloud, "cloud"),
    )
    for label, platform, role in platform_roles:
        steps.append(
            SideCommandTask(
                title=f"Collect the {label} control-plane log",
                command=collect_control_plane_log(
                    executor=executor,
                    role=role,
                    namespace=platform.namespace,
                    destination=run_dir / f"control-plane-{label}.log",
                    title=f"Collect the {label} control-plane log",
                ),
            )
        )
    return local_summary_path


def build_offload_loadtest_plan(
    config: ScenarioConfig,
    environment: EnvironmentConfig,
    bindings: RoleBindings,
    *,
    run_dir: Path,
    repo_root: Path | None = None,
    tool_root: Path | None = None,
    fetcher: RemoteFileFetcher | None = None,
    dry_run: bool = False,
) -> Workflow:
    """Compile the offload-loadtest scenario into a Sonata workflow.

    Two clusters, each `add_platform` — the same code validate and loadtest use.
    The legacy builder had its own `cloud_deployment_specs` and
    `edge_deployment_specs`, both re-roled copies of validate's, plus a cleanup
    list the runner had to remember for four registrations across two clusters.
    """
    if config.workflow != "offload-loadtest":
        raise ValueError("offload load-test plan requires an offload-loadtest scenario")
    require_offload_environment(environment)
    if config.offload_experiment is not None:
        from nanolab.plans.offload_experiment import build_experiment

        return build_experiment(
            config,
            environment,
            bindings,
            run_dir=run_dir,
            repo_root=repo_root or Path.cwd(),
            fetcher=fetcher,
            dry_run=dry_run,
        )
    if len(config.functions) != 2:
        raise ValueError(
            "offload-loadtest requires exactly two functions: [offloadable, control]"
        )
    offloadable_key, control_key = config.functions
    root = repo_root or Path.cwd()
    # timeout_ms is also the offload gateway's remote-call budget (edge gives up
    # locally once it elapses) — the default 5s is too tight for a cross-VM hop
    # to a function pod that may still be warming up under real load.
    offloadable = replace(
        sonata_function(
            resolve_function(
                config, offloadable_key, source_root=repo_root, tool_root=tool_root
            )
        ),
        concurrency=2,
        queue_size=8,
        timeout_ms=15000,
    )
    control = replace(
        sonata_function(
            resolve_function(
                config, control_key, source_root=repo_root, tool_root=tool_root
            )
        ),
        concurrency=2,
        queue_size=8,
        # The control must never be offloaded: if it were, the conservation
        # check could not tell offloaded traffic from ordinary traffic.
        offload={"enabled": False},
    )

    edge_host = _role_host(environment, "stack", dry_run=dry_run)
    cloud_host = _role_host(environment, "cloud", dry_run=dry_run)
    local, edge_url, cloud_url, backend = _platform_endpoints(
        environment, edge_host, cloud_host
    )

    request = OffloadLoadtestRequest(
        # The cloud absorbs whatever the edge sheds, so it must not reproduce the
        # edge's own admission pressure: registering it with the edge's tight
        # concurrency made the cloud reject most offloaded calls itself.
        cloud=_platform(
            (replace(offloadable, concurrency=20, queue_size=100),),
            label="cloud",
            role="cloud",
            build=config.build,
            repo_root=root,
            backend=backend,
        ),
        edge=_platform(
            (offloadable, control),
            label="edge",
            role="stack",
            build=config.build,
            repo_root=root,
            backend=backend,
            offload_target=None if local else cloud_url,
        ),
    )

    requires = _local_requirements(local=local, bindings=bindings, root=root)

    dedicated_loadgen = "loadgen" in environment.roles
    k6_role: Literal["stack", "loadgen"] = "loadgen" if dedicated_loadgen else "stack"
    remote = not local
    script_path, summary_path = _loadtest_paths(
        environment,
        remote=remote,
        role=k6_role,
        run_dir=run_dir,
        tool_root=tool_root,
    )

    executor = RoleBoundCommandTaskExecutor(bindings)
    steps: list[Any] = [
        CommandTask(
            title="Check k6 is usable",
            argv=("k6", "version"),
            executor=executor,
            role=k6_role,
            options=CommandOptions(cwd=root),
        ),
        CommandTask(
            title="Prepare the run directory",
            argv=prepare_run_directory_argv(summary_path, remote=remote),
            executor=executor,
            role=k6_role,
            options=CommandOptions(cwd=root),
        ),
        RunK6Task(
            run_k6=K6Task(
                executor=executor,
                role=k6_role,
                title="Run k6",
                config=K6Config(
                    script_path=script_path,
                    target_url=edge_url,
                    summary_output_path=summary_path,
                    env={
                        "NANOFAAS_URL": edge_url,
                        "OFFLOADABLE_FUNCTION": offloadable.name,
                        "CONTROL_FUNCTION": control.name,
                        "OFFLOADABLE_RATE": _OFFLOADABLE_RATE,
                        "CONTROL_RATE": _CONTROL_RATE,
                        "DURATION": _K6_DURATION,
                    },
                ),
                remote_dir=".",
            ),
            evidence=(
                (
                    FetchVmResults(
                        task_id="",
                        title="Fetch k6 results",
                        fetcher=fetcher,
                        remote_source=str(summary_path),
                        local_dest=run_dir,
                    ),
                )
                if remote and fetcher is not None
                else ()
            ),
            title="Run the mixed-policy k6 script",
        ),
    ]

    local_summary_path = _append_result_collection_steps(
        steps,
        local=local,
        remote=remote,
        fetcher=fetcher,
        summary_path=summary_path,
        run_dir=run_dir,
        request=request,
        executor=executor,
    )

    steps.append(
        EvaluateConservationTask(
            evaluate=EvaluateOffloadConservation(
                task_id="",
                title="Evaluate offload conservation",
                k6_summary_path=local_summary_path,
                # NOSONAR (S5332): the actuator ports are local and plain HTTP is
                # what the control plane serves.
                edge_metrics_url=(
                    f"http://{edge_host}:"
                    f"{_LOCAL_EDGE_ACTUATOR_PORT if local else _ACTUATOR_PORT}"
                    "/actuator/prometheus"
                ),
                cloud_metrics_url=(
                    f"http://{cloud_host}:"
                    f"{_LOCAL_CLOUD_ACTUATOR_PORT if local else _ACTUATOR_PORT}"
                    "/actuator/prometheus"
                ),
                offloadable=offloadable.name,
                control=control.name,
                output_path=run_dir / "offload-report.json",
                executor=executor if remote else None,
            )
        )
    )

    return build_offload_loadtest_workflow(
        request,
        bindings,
        cwd=root,
        load=Steps(title="Run the offload load test", steps=tuple(steps)),
        requires=requires,
        cloud_local_endpoint=cloud_url,
        edge_local_endpoint=edge_url,
    )
