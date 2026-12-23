"""Compile a load-test scenario into a Sonata workflow.

Both backends are served from here: the k6 script and stage shape the profile
asks for, the Prometheus queries the loaded modules can answer, the report and
gate tasks, and — when the scenario asks — the autoscaling and concurrency
watchers that turn a run into a trajectory rather than a single number.
"""

from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any, cast

from sonata_engine import Resource, Steps, Task, Workflow
from sonata_tasks.command import CommandTask
from sonata_tasks.execution.bindings import (
    CommandTaskExecutor,
    RoleBindings,
    RoleBoundCommandTaskExecutor,
)
from sonata_tasks.execution.models import CommandOptions
from sonata_tasks.registry import docker_registry_resource
from sonata_tasks.tasks.models import CommandTaskSpec

from nanolab.application.functions import (
    resolve_function,
    resolve_function_definition,
    sonata_function,
)
from nanolab.application.loadtest_policy import (
    BURST_TOTAL_BUDGET as BURST_TOTAL_BUDGET,
)
from nanolab.application.loadtest_policy import (
    CONCURRENCY_CEILING as CONCURRENCY_CEILING,
)
from nanolab.application.loadtest_policy import (
    CONCURRENCY_COOLDOWN_MS as CONCURRENCY_COOLDOWN_MS,
)
from nanolab.application.loadtest_policy import (
    CONCURRENCY_FUNCTION_CPUS as CONCURRENCY_FUNCTION_CPUS,
)
from nanolab.application.loadtest_policy import (
    CONCURRENCY_FUNCTION_RESOURCES as CONCURRENCY_FUNCTION_RESOURCES,
)
from nanolab.application.loadtest_policy import (
    CONCURRENCY_QUEUE_SIZE as CONCURRENCY_QUEUE_SIZE,
)
from nanolab.application.loadtest_policy import (
    END_TO_END_P95_BUDGET_MS as END_TO_END_P95_BUDGET_MS,
)
from nanolab.application.loadtest_policy import (
    OPEN_LOOP_PEAK_RPS as OPEN_LOOP_PEAK_RPS,
)
from nanolab.application.loadtest_policy import (
    PAYLOAD_P95_BUDGET_MS as PAYLOAD_P95_BUDGET_MS,
)
from nanolab.application.loadtest_policy import (
    TARGET_LATENCY_MS as TARGET_LATENCY_MS,
)
from nanolab.application.loadtest_policy import (
    burst_peak_vus as burst_peak_vus,
)
from nanolab.application.loadtest_policy import (
    concurrency_control_setup as concurrency_control_setup,
)
from nanolab.application.loadtest_policy import (
    concurrency_function_resources as concurrency_function_resources,
)
from nanolab.application.loadtest_policy import (
    controller_settings as controller_settings,
)
from nanolab.application.loadtest_policy import (
    drain_checkpoints as drain_checkpoints,
)
from nanolab.application.loadtest_policy import (
    end_to_end_p95_budget_ms as end_to_end_p95_budget_ms,
)
from nanolab.application.loadtest_policy import (
    is_co_tenancy as is_co_tenancy,
)
from nanolab.application.loadtest_policy import (
    k6_environment as k6_environment,
)
from nanolab.application.loadtest_policy import (
    load_script_name as load_script_name,
)
from nanolab.application.loadtest_policy import (
    management_url_for as management_url_for,
)
from nanolab.application.loadtest_policy import (
    neighbour_name as neighbour_name,
)
from nanolab.application.loadtest_policy import (
    payload_corpus_path as payload_corpus_path,
)
from nanolab.application.vm_provider import vm_request_for_role
from nanolab.config.environment import EnvironmentConfig
from nanolab.config.scenario import CONTROL_PLANE_RESOURCES, ScenarioConfig
from nanolab.core.deployment import REGISTRY_CONTAINER_NAME
from nanolab.core.execution import ExecutionRole
from nanolab.functions.catalog import configured_functions_root
from nanolab.metrics.catalogue import queries_for
from nanolab.plans.validate import (
    _require_pinned_catalog,
    recipe_run_tag,
    require_recipe_environment,
)
from nanolab.tasks.components.bootstrap import remote_project_dir
from nanolab.tasks.components.helm import control_plane_helm_values, helm_set_args
from nanolab.tasks.compose import (
    DockerComposeProject,
    compose_endpoints_lock,
    docker_compose_resource,
)
from nanolab.tasks.containerd_maven import repository_for_build
from nanolab.tasks.containerd_rootless import (
    RootlessRun,
    control_plane_resource,
    prometheus_resource,
    registry_resource,
    run_for_environment,
)
from nanolab.tasks.diagnostics import (
    collect_control_plane_log,
    collect_rootless_control_plane_log,
)
from nanolab.tasks.k6 import K6Task
from nanolab.tasks.loadtest import (
    CapturePrometheusTask,
    EvaluateGateTask,
    ObserveDrainStep,
    RecordRecipeImageTask,
    ReportCoTenancyTask,
    RunK6Task,
    SideCommandTask,
    VerifyAutoscalingTask,
    VerifyConcurrencyTask,
    WriteConcurrencyReportTask,
    WriteMixedHttpAccountingTask,
    WriteReportTask,
    WriteSummaryTask,
    build_loadtest_workflow,
    loadtest_composite,
)
from nanolab.tasks.loadtest.autoscaling import (
    HttpReplicaProbe,
    ReplicaProbe,
    ReplicaStatusProbe,
    ReplicaWatcher,
    VerifyAutoscalingReplicas,
    VerifyInitialAutoscalingReplicas,
)
from nanolab.tasks.loadtest.concurrency import (
    ConcurrencyWatcher,
    ConcurrencyWatcherGroup,
    ScrapeConcurrencyProbe,
)
from nanolab.tasks.loadtest.models import K6Config, K6Stage, PrometheusQuery
from nanolab.tasks.loadtest.ports import PrometheusClient, RemoteFileFetcher
from nanolab.tasks.loadtest.report import ReportPhase, WriteConcurrencyReport
from nanolab.tasks.loadtest.resources import (
    DockerEngineProbe,
    ResourceWatcher,
    ResourceWatcherGroup,
)
from nanolab.tasks.loadtest.soak import ObserveDrainTask
from nanolab.tasks.loadtest.tasks import (
    CapturePrometheusSnapshot,
    FetchVmResults,
    WriteK6Report,
    WriteLoadtestSummary,
)
from nanolab.tasks.metrics import PrometheusScrapeCheckTask, management_base_url
from nanolab.tasks.platform import Backend, Build, Platform, PlatformRequest
from nanolab.tasks.recipes.validation import (
    RecipeImageCheckTask,
    recipe_compose_resource,
)
from nanolab.tasks.recipes.workflow import RecipeBinding, recipe_distribution_resource
from nanolab.workspace.paths import bundled_assets_root, platform_root
from nanolab.workspace.provenance import source_fingerprint

_REMOTE_DIR = "."
_HPA_METRIC_WAIT_SECONDS = 180


def _default_prometheus_queries(
    function_name: str,
    neighbour: str | None = None,
    *,
    modules: tuple[str, ...] = (),
    hpa: bool = False,
    heap_metrics_required: bool = True,
    container_functions: tuple[str, ...] | None = None,
    completion_latency: bool = False,
    function_runtime: bool = False,
) -> tuple[PrometheusQuery, ...]:
    """Return the metrics this run can meaningfully be asked about.

    The list used to be written out here, flat, with no idea which modules were
    compiled in. It asked `async-queue` for a depth that reads 0 under
    synchronous traffic and never asked `sync-queue` for anything at all, so a
    comparison run recorded zero rejections against 29,555 real ones. The
    catalogue is grouped by publisher for that reason.
    """
    return queries_for(
        function_name,
        modules=modules,
        neighbour=neighbour,
        hpa=hpa,
        heap_metrics_required=heap_metrics_required,
        container_functions=container_functions,
        completion_latency=completion_latency,
        function_runtime=function_runtime,
    )


class _RoleRunner:
    """The VM-command shape the legacy replica probe expects, bound to a role."""

    def __init__(self, bindings: RoleBindings, role: ExecutionRole) -> None:
        self._executor = bindings.executor_for(role)
        self._role: ExecutionRole = role

    def run_vm_command(
        self,
        argv: tuple[str, ...],
        *,
        env: dict[str, str],
        remote_dir: str | None,
        dry_run: bool,
    ) -> Any:
        return self._executor.run(
            CommandTaskSpec(
                task_id="",
                summary="Run k6",
                argv=argv,
                role=self._role,
                options=CommandOptions(env=env, remote_dir=remote_dir),
            ),
            dry_run=dry_run,
        )


def _validate_loadtest(
    config: ScenarioConfig, environment: EnvironmentConfig
) -> Backend:
    if config.workflow != "loadtest":
        raise ValueError("load-test plan requires a loadtest scenario")
    backend: Backend = config.backend or "k8s"
    if backend == "container" and environment.provider != "local":
        raise ValueError("container load-test requires a local environment")
    # An HPA with minReplicas 0 is rejected by the API server unless the cluster
    # was provisioned with feature-gates=HPAScaleToZero=true, and that gate comes
    # from the environment role (provision-k3s.yml), not from the scenario. Paired
    # wrongly the run reaches the function registration and dies there on a 500
    # retried eleven times, with the real cause only in the control-plane log.
    if (
        backend == "k8s"
        and config.hpa_scale_to_zero
        and not environment.target("stack").hpa_scale_to_zero
    ):
        raise ValueError(
            "scenario asks for hpaScaleToZero but the environment's stack role "
            "does not: the cluster is provisioned without "
            "feature-gates=HPAScaleToZero=true and the API server will refuse "
            "an HPA with minReplicas 0. Use an environment that sets "
            "hpaScaleToZero on its stack role, such as "
            "environments/multipass-hpa-scale-to-zero.yaml"
        )
    return backend


def _autoscaling_setup(
    config: ScenarioConfig,
) -> tuple[bool, int, dict[str, object] | None]:
    hpa = config.autoscaling_strategy == "HPA"
    hpa_scale_to_zero = hpa and config.hpa_scale_to_zero
    replica_floor = 0 if hpa_scale_to_zero or not hpa else 1
    scaling_config: dict[str, object] | None = None
    if config.autoscaling:
        scaling_config = {
            "strategy": config.autoscaling_strategy,
            "minReplicas": replica_floor,
            "maxReplicas": 5,
            # rps, not in_flight: in-flight concurrency is throughput x service
            # time, which for this function sits below 1 at any rate the load
            # test produces, and is capped at the queue's concurrency limit
            # anyway. This target type is `Value` (KubernetesMetricsTranslator),
            # not `AverageValue`, so the recommendation is
            # ceil(currentReplicas * value / target) — it multiplies by the
            # current replica count, not divides. The metric is also a
            # control-plane-wide sum rather than per-pod, so any target below
            # the offered rate drives the recommendation straight to
            # maxReplicas. 100 is therefore an upper-bound trigger, not a
            # proportional setpoint; switching the translator to
            # `AverageValue` is the open follow-up that would make it
            # proportional.
            "metrics": [{"type": "rps", "target": "100"}],
        }
    return hpa, replica_floor, scaling_config


def _resolve_with_prebuilt_images(
    config: ScenarioConfig,
    repo_root: Path | None,
    tool_root: Path | None,
    prebuilt_function_images: Mapping[str, str] | None,
) -> tuple[tuple[Any, ...], bool]:
    resolved = tuple(
        resolve_function(config, key, source_root=repo_root, tool_root=tool_root)
        for key in config.functions
    )
    # The two halves are independent, and coupling them breaks the container backend:
    # there the control plane validates a function image by pulling it from the run's
    # own registry, so functions declared prebuilt but never pushed leave that registry
    # empty and every registration fails. A caller may therefore supply a control-plane
    # image and still let the functions be built and pushed.
    functions_prebuilt = prebuilt_function_images is not None
    if prebuilt_function_images is not None:
        missing = [
            function.key
            for function in resolved
            if not prebuilt_function_images.get(function.key)
        ]
        if missing:
            raise ValueError("missing prebuilt function images: " + ", ".join(missing))
        resolved = tuple(
            replace(function, image=prebuilt_function_images[function.key])
            for function in resolved
        )
    return resolved, functions_prebuilt


def _resolve_functions(
    config: ScenarioConfig,
    repo_root: Path | None,
    tool_root: Path | None,
    scaling_config: dict[str, object] | None,
    prebuilt_function_images: Mapping[str, str] | None,
    concurrency: int = 4,
    resources_for: Callable[[str], dict[str, dict[str, float]]] | None = None,
    function_concurrency: int | None = None,
    function_queue_size: int | None = None,
) -> tuple[tuple[Any, ...], bool]:
    resolved, functions_prebuilt = _resolve_with_prebuilt_images(
        config, repo_root, tool_root, prebuilt_function_images
    )
    functions = tuple(sonata_function(function) for function in resolved)
    if config.load_profile == "function-runtime":
        functions = tuple(
            replace(
                function, concurrency=2, queue_size=20, timeout_ms=30000, max_retries=3
            )
            for function in functions
        )
    if scaling_config is not None:
        functions = tuple(
            replace(
                function,
                scaling_config=scaling_config,
                timeout_ms=30000,
                concurrency=concurrency,
                queue_size=CONCURRENCY_QUEUE_SIZE,
                **(
                    {"resources": resources_for(function.name)}
                    if resources_for is not None
                    else {}
                ),
            )
            for function in functions
        )
    if scaling_config is None and resources_for is not None:
        functions = tuple(
            replace(function, resources=resources_for(function.name))
            for function in functions
        )
    if function_concurrency is not None or function_queue_size is not None:
        functions = tuple(
            replace(
                function,
                concurrency=(
                    function_concurrency
                    if function_concurrency is not None
                    else function.concurrency
                ),
                queue_size=(
                    function_queue_size
                    if function_queue_size is not None
                    else function.queue_size
                ),
            )
            for function in functions
        )
    return functions, functions_prebuilt


def _additional_modules(
    autoscaling: bool, hpa: bool, concurrency_control: bool = False
) -> tuple[str, ...]:
    modules: list[str] = []
    if autoscaling:
        if not hpa:
            modules.append("autoscaler")
        modules.append("async-queue")
    if concurrency_control:
        # No autoscaler: the governor has had its own tick loop since nanofaas
        # #180 and no longer needs ScalingStrategy.INTERNAL. No sync-queue
        # either - its admission control would reject under the very load the
        # governor is being watched through, which muddies the reading. The
        # async queue is what actually enforces the limit
        # (FunctionQueueState.tryAcquireSlot), so it is required.
        modules.extend(("concurrency-control", "async-queue"))
    return tuple(modules)


def _validate_remote_run_dir(remote_run_dir: Path | None, home: str) -> None:
    if remote_run_dir is None:
        return
    requested = PurePosixPath(str(remote_run_dir))
    selected_home = PurePosixPath(home)
    try:
        relative = requested.relative_to(selected_home)
    except ValueError:
        relative = PurePosixPath()
    parts = relative.parts
    run_number = requested.name.removeprefix("run-")
    if (
        not requested.is_absolute()
        or ".." in requested.parts
        or len(parts) != 4
        or parts[0] != "nanofaas-release"
        or not parts[1]
        or parts[2] != "benchmarks"
        or not run_number.isdigit()
        or int(run_number) < 1
    ):
        raise ValueError("remote run directory must be an absolute run-N child")


def _resolve_script_and_summary(
    config: ScenarioConfig,
    environment: EnvironmentConfig,
    *,
    remote: bool,
    dedicated: bool,
    remote_run_dir: Path | None,
    run_dir: Path,
    script_name: str | None = None,
) -> tuple[Path, Path]:
    script_name = script_name or load_script_name(config)
    if remote:
        role_target = environment.target("loadgen" if dedicated else "stack")
        home = role_target.remote_home
        script_path = Path(home) / f"nanolab-assets/k6/{script_name}"
        _validate_remote_run_dir(remote_run_dir, home)
        # One directory per run: two runs never write into each other's, and a
        # failed transfer survives the next attempt's cleanup.
        output_dir = (remote_run_dir or Path(home) / "nanofaas-loadtest") / (
            recipe_run_tag(run_dir)
        )
        summary_path = output_dir / "k6-summary.json"
    else:
        script_path = bundled_assets_root() / "k6" / script_name
        summary_path = run_dir / "k6-summary.json"
    return script_path, summary_path


def _control_plane_resources(
    config: ScenarioConfig,
) -> dict[str, dict[str, float | int | str]] | None:
    """Return the resource limits declared for the control plane itself.

    Reuses the `resources` map rather than adding a field beside it: a scenario
    that already says what a function may use should say it the same way for the
    process serving that function.
    """
    spec = config.resources.get(CONTROL_PLANE_RESOURCES)
    return (
        spec.model_dump(by_alias=True, exclude_none=True) if spec is not None else None
    )


def _build_platform_request(
    *,
    backend: Backend,
    build: Build,
    functions: tuple[Any, ...],
    additional_modules: tuple[str, ...],
    functions_prebuilt: bool,
    prebuilt_control_plane_image: str | None,
    root: Path,
    remote_repo_root: Path | None,
    hpa: bool,
    container_metrics: bool = False,
    control_plane_resources: dict[str, dict[str, float | int | str]] | None = None,
    concurrency_total_budget: str = "",
) -> PlatformRequest:
    request = PlatformRequest(
        backend=backend,
        build=build,
        functions=functions,
        additional_modules=additional_modules,
        # Building follows the FUNCTION images, not the control plane's: a prebuilt
        # control plane says nothing about whether the functions exist yet.
        build_images=functions_prebuilt is False,
        build_control_plane=backend in ("k8s", "containerd"),
        # Pushing does not follow building. On the container backend the control plane
        # validates a function image by pulling it from the run's own registry, which is
        # created empty every time, so an image that was built elsewhere still has to be
        # put there — otherwise naming a prebuilt function is the same as
        # naming one that does not exist.
        push_function_images=backend in ("container", "containerd"),
        control_plane_image=prebuilt_control_plane_image,
        source_fingerprint=source_fingerprint(root),
        helm_chart=(
            str(remote_repo_root / "deploy/helm/nanofaas")
            if remote_repo_root is not None
            else "deploy/helm/nanofaas"
        ),
    )
    if backend == "k8s":
        # NodePort because the load generator reaches the control plane from outside
        # the cluster, unlike validate which curls it from within the VM.
        helm_values = control_plane_helm_values(
            namespace=request.namespace,
            control_plane_image=request.control_plane_image_reference(),
            expose_node_port=True,
            metrics_profile="advanced",
            container_metrics=container_metrics,
            control_plane_resources=control_plane_resources,
        )
        if hpa:
            helm_values["hpa-metrics-adapter.enabled"] = "true"
            helm_values["hpa-metrics-adapter.metricsRelistInterval"] = "10s"
            # The adapter says what the HPA is told; this says what the HPA did
            # with it. Without it a run records the replica counts and the metric
            # value but not the controller's own verdict, so a plateau at
            # maxReplicas cannot be told apart from a metric that stopped rising.
            helm_values["kube-state-metrics.enabled"] = "true"
        budget_args = (
            (
                "--set",
                "controlPlane.extraEnv[0].name="
                "NANOFAAS_CONCURRENCY_CONTROL_TOTAL_BUDGET",
                "--set-string",
                f"controlPlane.extraEnv[0].value={concurrency_total_budget}",
            )
            if concurrency_total_budget
            else ()
        )
        request = replace(
            request,
            helm_values=(*helm_set_args(helm_values), *budget_args),
        )
    return request


def compose_control_plane_modules(additional_modules: tuple[str, ...]) -> str:
    """Return the module set compiled into the container control-plane image.

    This is a build arg, not a runtime toggle, so it decides what the image
    contains rather than what it enables. The deployment provider is always
    needed to run functions at all; the rest is whatever the scenario asked for,
    falling back to a valid autoscaling set for scenarios that ask for nothing.
    """
    selected = additional_modules or ("autoscaler", "async-queue")
    return ",".join(("container-deployment-provider", *tuple(selected)))


def shared_cpuset(config: ScenarioConfig) -> str:
    """Return the cores every function container is pinned to, or "" if unpinned.

    Only the co-tenancy run asks for this, and it is the whole point of that run.
    Without it each function gets its own `--cpus` quota, so on an eleven-core
    machine two functions capped at four each never touch: the first co-tenancy
    measurement found cross-talk so weak precisely because the neighbours shared
    a control plane and nothing else. Pinning both to the same four cores makes
    the budget the governors divide a quantity that actually exists.

    The set matches the per-function CPU limit, so the pair together get what one
    of them would have had alone.
    """
    if not is_co_tenancy(config):
        return ""
    return f"0-{CONCURRENCY_FUNCTION_CPUS - 1}"


def concurrency_budget(config: ScenarioConfig) -> str:
    """Return the platform-wide BUDGETED allowance, or "" for the default.

    It has to sit in a window with a floor and a ceiling, and the first run of
    this profile missed the floor.

    The ceiling is `functions x per-function ceiling` (16 here): at or above it
    the sum of the asks can never reach the budget, nothing is ever scarce, and
    BUDGETED becomes an expensive way to be per-function. The platform default
    is worse still — it scales with the control plane's cores, 44 on this host.

    The floor is what the offered load needs. Under contention each function
    gets `budget / functions`, and anything beyond `share + queue` has nowhere
    to go, so a budget below `functions x (peak - queue)` manufactures
    rejections out of the arithmetic. The first run set the budget to 8 while
    the load peaked at 105 against a queue of 100: each function held 4 of 104
    places against 105 arrivals, and the 86,302 rejections that followed said
    nothing about the controller.

    12 sits between the two, and it is also close to the measured truth: the
    shared four cores carried 14 in flight at full throughput, so 12 is a real
    capacity statement rather than an artificial squeeze.
    """
    if config.concurrency_total_budget is not None:
        return str(config.concurrency_total_budget)
    if not is_co_tenancy(config) or config.concurrency_mode != "BUDGETED":
        return ""
    return str(BURST_TOTAL_BUDGET)


NATIVE_CONTROL_PLANE_IMAGE = "nanofaas/control-plane:native"


def _build_platform_requires(
    backend: str,
    executor: RoleBoundCommandTaskExecutor,
    root: Path,
    additional_modules: tuple[str, ...] = (),
    cpuset: str = "",
    budget: str = "",
    native_control_plane: bool = False,
    control_plane_image: str | None = None,
    rootless_run: RootlessRun | None = None,
) -> tuple[Any, ...]:
    platform_requires = ()
    if backend == "container":
        endpoints = compose_endpoints_lock(executor=executor, role="host")
        registry = docker_registry_resource(
            executor=executor,
            role="host",
            container=REGISTRY_CONTAINER_NAME,
            requires=(endpoints,),
        )
        env = {
            "NANOFAAS_CONTROL_PLANE_MODULES": compose_control_plane_modules(
                additional_modules
            ),
            "NANOFAAS_CONTAINER_LOCAL_CPUSET": cpuset,
            "NANOFAAS_CONCURRENCY_CONTROL_TOTAL_BUDGET": budget,
        }
        # An image named by the caller is used as it is, exactly as a native one is.
        # Compose declares both `image:` and `build:`, so leaving the build on would
        # recompile from the Dockerfile and tag the result with the given name — and in
        # prebuilt mode the jar that Dockerfile copies was deliberately never built, so
        # the container starts and dies instead of merely measuring the wrong artefact.
        prebuilt_image = (
            NATIVE_CONTROL_PLANE_IMAGE if native_control_plane else control_plane_image
        )
        if prebuilt_image is not None:
            env["NANOFAAS_CONTROL_PLANE_IMAGE"] = prebuilt_image
        compose = docker_compose_resource(
            DockerComposeProject(
                name="nanofaas-loadtest",
                file=Path("deploy/compose/compose.yaml"),
                ready_url="http://127.0.0.1:8081/actuator/health/readiness",
                env=env,
                # A native image is compiled beforehand and must be used as it
                # is: the compose service declares both `image:` and `build:`,
                # so `--build` would rebuild from the Dockerfile and tag the JVM
                # result with the native image's name.
                build=prebuilt_image is None,
            ),
            executor=executor,
            cwd=root,
            requires=(registry,),
            endpoints=endpoints,
        )
        platform_requires = (
            registry,
            compose,
        )
    elif backend == "containerd":
        if rootless_run is None:
            raise ValueError("containerd load-test requires a rootless run")
        registry = registry_resource(rootless_run, executor=executor, role="stack")
        metrics = prometheus_resource(
            rootless_run, executor=executor, role="stack", requires=(registry,)
        )
        platform_requires = (registry, metrics)
    return platform_requires


def _recipe_container_platform(
    config: ScenarioConfig,
    *,
    executor: RoleBoundCommandTaskExecutor,
    root: Path,
    run_dir: Path,
    functions: tuple[Any, ...],
    additional_modules: tuple[str, ...],
) -> tuple[RecipeBinding, tuple[Any, ...]]:
    """Publish one staged distribution before starting the load-test stack."""
    catalog = configured_functions_root()
    root = (platform_root(root) or root) if catalog else root
    pins = _require_pinned_catalog(root, catalog) if catalog else None
    if config.recipe_profile is None:
        raise ValueError("recipe loadtest requires a recipe profile")
    endpoints = compose_endpoints_lock(executor=executor, role="host")
    registry = docker_registry_resource(
        executor=executor,
        role="host",
        container=REGISTRY_CONTAINER_NAME,
        requires=(endpoints,),
    )
    selected = {
        function.name: (
            resolve_function_definition(key, catalog or root).family,
            resolve_function_definition(key, catalog or root).runtime,
        )
        for key, function in zip(config.functions, functions, strict=True)
    }
    modules = frozenset(
        compose_control_plane_modules(additional_modules).split(",")
    ) | {"build-metadata"}
    distribution = recipe_distribution_resource(
        source=root,
        recipe=config.recipe_profile,
        run_dir=run_dir / "recipe",
        tag=recipe_run_tag(run_dir),
        executor=executor,
        functions=tuple(selected.values()),
        platform_sources=pins,
        requires=(registry,),
        required_modules=modules,
        exact_modules=True,
    )
    project = DockerComposeProject(
        name="nanofaas-loadtest",
        file=Path("deploy/compose/compose.yaml"),
        ready_url="http://127.0.0.1:8081/actuator/health/readiness",
        env={
            "NANOFAAS_CONTROL_PLANE_MODULES": compose_control_plane_modules(
                additional_modules
            ),
            "NANOFAAS_CONTAINER_LOCAL_CPUSET": shared_cpuset(config),
            "NANOFAAS_CONCURRENCY_CONTROL_TOTAL_BUDGET": concurrency_budget(config),
        },
        build=False,
    )
    compose = recipe_compose_resource(
        project,
        distribution=distribution,
        executor=executor,
        cwd=root,
        requires=(registry,),
        endpoints=endpoints,
    )
    return (
        RecipeBinding(
            distribution=distribution,
            functions=selected,
            run_dir=run_dir,
            project=project,
        ),
        (registry, distribution, compose),
    )


def _build_run_k6(
    *,
    executor: CommandTaskExecutor,
    load_role: ExecutionRole,
    control_plane_url: str,
    script_path: Path,
    summary_path: Path,
    target: Any,
    stages: tuple[tuple[str, int], ...] | None,
    config: ScenarioConfig,
    env_overrides: Mapping[str, str] | None = None,
    remote: bool,
    payload_path: Path | None = None,
    events_path: Path | None = None,
) -> K6Task:
    return K6Task(
        executor=executor,
        role=load_role,
        title="Run k6",
        config=K6Config(
            script_path=script_path,
            target_url=control_plane_url,
            summary_output_path=summary_path,
            stages=tuple(
                K6Stage(duration=duration, target=count)
                # `is not None`, not `or`: a caller whose script carries its own k6
                # scenarios passes an empty tuple to mean "no --stage flags", and
                # under `or` that empty tuple would fall through to the defaults and
                # override the scenarios it was trying to leave alone.
                for duration, count in (
                    stages if stages is not None else _default_stages(config)
                )
            ),
            env={
                **(
                    {
                        "NANOFAAS_CONTRACT": str(
                            payload_path.parent.parent / "tests/runtime-contract.json"
                        )
                    }
                    if config.load_profile == "function-runtime"
                    and payload_path is not None
                    else {}
                ),
                **k6_environment(config, control_plane_url, target.name),
                **dict(env_overrides or {}),
            },
            payload_path=payload_path,
            # console.log lines go to this file as k6 writes them, so events
            # emitted before a request survive a generator that is killed.
            process_env=(
                {"K6_CONSOLE_OUTPUT": str(events_path)}
                if events_path is not None
                else {}
            ),
        ),
        # Solo per un ruolo di carico remoto. L'executor locale rifiuta qualunque
        # remote_dir, e un load-test `container` DEVE girare su un environment locale
        # (_container_urls lo impone): passarlo sempre rendeva impossibile eseguire ogni
        # scenario container con carico - l'unico environment che accettano e' quello
        # che rifiuta l'opzione. Si vedeva come "the host executor does not support
        # remote_dir" allo step k6, dopo aver gia' costruito e avviato tutto lo stack.
        remote_dir=_REMOTE_DIR if remote else None,
    )


_BENCHMARK_STAGES = {
    "quick": ((5, 3), (15, 8), (15, 12), (5, 0)),
    "standard": ((10, 5), (30, 10), (30, 20), (30, 20), (10, 0)),
    "stress": ((20, 10), (60, 20), (60, 35), (60, 35), (20, 0)),
}


def _benchmark_stages(config: ScenarioConfig) -> tuple[tuple[str, int], ...]:
    seconds = config.load_seconds
    if seconds is None:
        stages = _BENCHMARK_STAGES[config.load_profile]
    else:
        # Keep the minimum duration of each phase even for a short request.
        up = max(5, seconds // 10)
        low = max(10, seconds * 30 // 100)
        high = max(10, seconds * 40 // 100)
        sustain = max(5, seconds * 15 // 100)
        down = max(5, seconds - up - low - high - sustain)
        stages = ((up, 5), (low, 10), (high, 20), (sustain, 20), (down, 0))
    peak = max(target for _, target in stages)
    limit = config.load_vus or peak
    return tuple(
        (f"{duration}s", max(1, round(target / peak * limit)) if target else 0)
        for duration, target in stages
    )


def _default_stages(
    config: ScenarioConfig,
) -> tuple[
    tuple[str, int], ...
]:  # NOSONAR (S8495): stage count depends on the selected profile
    if config.load_profile in _BENCHMARK_STAGES or config.load_profile == "custom":
        return _benchmark_stages(config)
    if config.load_profile == "function-runtime":
        return ()
    if is_co_tenancy(config):
        # None: the phases live in the script, and a --stage flag would override
        # the scenarios that stagger them.
        return ()
    if config.autoscaling:
        return (("10s", 10), ("20s", 20), ("90s", 20), ("10s", 0))
    if config.concurrency_control and config.load_profile == "saturation":
        # Deliberately past what the queue can absorb. With no think time each VU
        # holds one request, so 200 VUs offer 200 concurrent against a limit in
        # the single digits and a queue of 100: the surplus has nowhere to go and
        # is rejected, which is the only way to compare controllers on the
        # requests they shed. The light phases either side keep the baseline
        # honest and show whether the controller recovers.
        return (("45s", 10), ("15s", 200), ("180s", 200), ("60s", 10))
    if config.concurrency_control:
        # Light, then heavy, then light again. The governor raises the limit
        # while the function answers at its best, backs it off once the service
        # time degrades, and raises it again on the way out; a run that stopped
        # at the heavy phase could not tell a governor that recovers from one
        # stuck at minTargetInFlightPerPod.
        #
        # The phases are long because a 150s version was not conclusive: the
        # limit held at its ceiling for the whole 60s of heavy load and only
        # began falling as the load receded, which reads the same whether the
        # controller reacts slowly or ignores the signal outright. Three minutes
        # of sustained load is some thirty downscale cooldowns, so a controller
        # that reacts at all has to show it; and two minutes of tail leaves room
        # for the climb back, which needs a step per cooldown.
        #
        # 50 VUs in the heavy phase, with the think time zeroed: in a closed loop
        # each VU holds one outstanding request, so in-flight is the VU count
        # until the limit intervenes, and 50 against a ceiling of 8 keeps the
        # limit saturated even after the governor has cut it. More would not add
        # load: delivered throughput is capped at limit/service-time whatever the
        # VU count, and the surplus only deepens a queue that rejects past 100.
        return (("60s", 2), ("30s", 50), ("180s", 50), ("120s", 2))
    return (("15s", 1), ("30s", 3))


def _build_replica_watcher(
    *,
    config: ScenarioConfig,
    backend: str,
    bindings: RoleBindings,
    control_plane_url: str,
    target: Any,
    request: PlatformRequest,
) -> tuple[ReplicaWatcher | None, ReplicaStatusProbe | None]:
    watcher: ReplicaWatcher | None = None
    replica_probe: ReplicaStatusProbe | None = None
    if config.autoscaling:
        if backend in ("container", "containerd"):
            replica_probe = HttpReplicaProbe(
                endpoint=control_plane_url,
                function_name=target.name,
            )
        else:
            replica_probe = ReplicaProbe(
                runner=_RoleRunner(bindings, "stack"),
                namespace=request.namespace,
                deployment_name=f"fn-{target.name}",
                remote_dir=_REMOTE_DIR,
            )
        watcher = ReplicaWatcher(replica_probe)
    return watcher, replica_probe


def _build_concurrency_watcher(
    *,
    config: ScenarioConfig,
    control_plane_url: str,
    target: Any,
) -> ConcurrencyWatcher | None:
    """Watches the governor's own gauge, which lives on the management port.

    The API port serves no view of the effective limit — there is no endpoint
    for it, only the `function_effective_concurrency` gauge in the metrics
    scrape — so the URL is derived the same way nanolab.tasks.metrics derives it.
    """
    if not config.concurrency_control:
        return None
    management_url = management_base_url(control_plane_url)
    return ConcurrencyWatcher(
        ScrapeConcurrencyProbe(management_url=management_url, function_name=target.name)
    )


def _build_concurrency_watchers(
    *,
    config: ScenarioConfig,
    control_plane_url: str,
    functions: tuple[Any, ...],
) -> ConcurrencyWatcherGroup | None:
    if not is_co_tenancy(config):
        return None
    management_url = management_base_url(control_plane_url)
    return ConcurrencyWatcherGroup(
        {
            function.name: ConcurrencyWatcher(
                ScrapeConcurrencyProbe(
                    management_url=management_url, function_name=function.name
                )
            )
            for function in functions
        }
    )


def _build_steps_after(  # NOSONAR (S107): all values describe one post-run task graph
    *,  # NOSONAR (S107): all values describe one post-run task graph
    remote: bool,
    executor: RoleBoundCommandTaskExecutor,
    summary_path: Path,
    run_dir: Path,
    fetcher: RemoteFileFetcher | None,
    watcher: ReplicaWatcher | None,
    concurrency_watcher: ConcurrencyWatcher | None = None,
    concurrency_watchers: ConcurrencyWatcherGroup | None = None,
    replica_probe: ReplicaStatusProbe | None,
    bindings: RoleBindings,
    request: PlatformRequest,
    target: Any,
    replica_floor: int,
    prometheus_client: PrometheusClient,
    # The functions to price from cAdvisor, empty when the scrape is off. Not a
    # free-form query list: one that bypassed the catalogue could not be promoted
    # to required, and would read an empty series as zero.
    container_functions: tuple[str, ...] | None = None,
    # Which modules the control plane under test was built with. The snapshot
    # asks each of them for what only it can answer, so this is not decoration:
    # without it a run with sync-queue records zero rejections while the platform
    # refuses work.
    observed_modules: tuple[str, ...] = (),
    hpa_metrics: bool = False,
    snapshot_lead_seconds: float | None = None,
    heap_metrics_required: bool = True,
    neighbour: str | None = None,
    concurrency_report: WriteConcurrencyReport | None = None,
    drain_minutes: int | None = None,
    management_url: str | None = None,
    fixed_concurrency: int | None = None,
    completion_latency: bool = False,
    function_runtime: bool = False,
    rootless_run: RootlessRun | None = None,
) -> list[Task[Any]]:
    after: list[Task[Any]] = []
    # First, because it has to sample while the stack is still up and before the
    # fetch and report steps spend time of their own. A drain observation taken
    # after the release steps would read an empty process, not a drained one.
    if drain_minutes is not None and management_url is not None:
        after.append(
            ObserveDrainStep(
                observe=ObserveDrainTask(
                    task_id="",
                    title="Observe drain",
                    management_url=management_url,
                    output_path=run_dir / "drain-populations.json",
                    checkpoints_s=drain_checkpoints(drain_minutes),
                )
            )
        )
    if concurrency_watchers is not None:
        after.append(
            ReportCoTenancyTask(
                watchers=concurrency_watchers,
                series_dir=run_dir,
                fixed_concurrency=fixed_concurrency,
            )
        )
    elif concurrency_watcher is not None:
        after.append(
            VerifyConcurrencyTask(
                watcher=concurrency_watcher,
                function_name=target.name,
                series_path=run_dir / "concurrency-series.json",
            )
        )
    if watcher is not None:
        after.append(
            VerifyAutoscalingTask(
                verifier=VerifyAutoscalingReplicas(
                    task_id="",
                    title="Verify autoscaling replicas",
                    runner=_RoleRunner(bindings, "stack"),
                    namespace=request.namespace,
                    deployment_name=f"fn-{target.name}",
                    remote_dir=_REMOTE_DIR,
                    watcher=watcher,
                    probe=replica_probe,
                    expected_final_replicas=replica_floor,
                )
            )
        )
    if remote:
        after.append(
            SideCommandTask(
                title="Collect the control-plane log",
                command=collect_rootless_control_plane_log(
                    run=rootless_run,
                    executor=executor,
                    role="stack",
                    destination=run_dir / "control-plane.log",
                )
                if rootless_run is not None
                else collect_control_plane_log(
                    executor=executor,
                    role="stack",
                    namespace=request.namespace,
                    destination=run_dir / "control-plane.log",
                    remote_dir=_REMOTE_DIR,
                ),
            )
        )
    after.extend(
        (
            CapturePrometheusTask(
                distribution=request.recipe.distribution
                if request and request.recipe
                else None,
                snapshot=lambda window: CapturePrometheusSnapshot(
                    task_id="",
                    title="Capture Prometheus snapshot",
                    client=prometheus_client,
                    queries=(
                        _default_prometheus_queries(
                            target.name,
                            neighbour,
                            modules=observed_modules,
                            hpa=hpa_metrics,
                            heap_metrics_required=heap_metrics_required,
                            container_functions=container_functions,
                            completion_latency=completion_latency,
                            function_runtime=function_runtime,
                        )
                    ),
                    window=window,
                    output_dir=run_dir,
                    lead_seconds=snapshot_lead_seconds,
                ),
            ),
            WriteReportTask(
                report=WriteK6Report(
                    task_id="",
                    title="Write the report",
                    data_dir=run_dir,
                    output_dir=run_dir,
                )
            ),
            WriteSummaryTask(
                summary=lambda autoscaling: WriteLoadtestSummary(
                    task_id="",
                    title="Write the summary",
                    data_dir=run_dir,
                    output_dir=run_dir,
                    # Cast, not a lie: WriteLoadtestSummary reads `.result` and
                    # nothing else. Widening its annotation would touch a class
                    # three workflows still share, for a shim the last of them
                    # will delete.
                    autoscaling=(
                        cast(VerifyAutoscalingReplicas, _AsResult(autoscaling))
                        if autoscaling is not None
                        else None
                    ),
                )
            ),
            EvaluateGateTask(),
        )
    )
    if concurrency_report is not None:
        # Last, and reading only files: a chart that fails to draw must not cost
        # the run the measurement it was going to describe.
        after.append(WriteConcurrencyReportTask(report=concurrency_report))
    return after


def _sampler(config: ScenarioConfig, run_dir: Path, inner: Any) -> Any:
    """Wrap the run's sampler so container memory and CPU get sampled too.

    For concurrency runs, whose report has somewhere to put it, and for a soak,
    whose whole subject is what each container still holds as time passes — and
    which on this backend has no other source, since cAdvisor was rejected here on
    evidence. Wrapped rather than added as a second slot because `RunK6Task` has
    one start/stop bracket, and both samplers have to cover exactly the window
    the load ran in.
    """
    if not config.concurrency_control and config.soak_minutes is None:
        return inner
    return ResourceWatcherGroup(
        watcher=ResourceWatcher(DockerEngineProbe()),
        series_path=run_dir / "resource-series.json",
        inner=inner,
    )


def burst_report_phases() -> tuple[ReportPhase, ...]:
    """Return the burst script's windows, named for what each one asks.

    Kept beside the plan that chooses the script rather than inside the report,
    which should not have to know the shape of a particular k6 file.
    """
    return (
        ReportPhase("A alone", 0, 120),
        ReportPhase("antiphase", 120, 240),
        ReportPhase("in phase", 240, 360),
    )


def _build_concurrency_report(
    config: ScenarioConfig, run_dir: Path
) -> WriteConcurrencyReport | None:
    """Only concurrency runs produce the series this reads, so only they get one."""
    if not config.concurrency_control:
        return None
    mode = config.concurrency_mode
    budget = concurrency_budget(config)
    cores = shared_cpuset(config)
    conditions = [
        f"mode {mode}",
        f"ceiling {config.fixed_concurrency or CONCURRENCY_CEILING}",
        f"queue {CONCURRENCY_QUEUE_SIZE}",
    ]
    if budget:
        conditions.append(f"shared budget {budget}")
    if cores:
        conditions.append(f"cores {cores} shared")
    if config.load_profile == "burst":
        conditions.append(f"peak {burst_peak_vus(config)} offered per function")
    return WriteConcurrencyReport(
        task_id="",
        title=f"Concurrency governor — {mode}",
        data_dir=run_dir,
        output_dir=run_dir,
        queue_size=CONCURRENCY_QUEUE_SIZE,
        phases=burst_report_phases() if config.load_profile == "burst" else (),
        subtitle=" · ".join(conditions),
    )


def prepare_run_directory_argv(
    summary_path: Path, *, remote: bool, events_path: Path | None = None
) -> tuple[str, ...]:
    """Return the command that readies a run's k6 output directory."""
    if remote:
        # The run's own remote directory: whatever is there was left by an
        # earlier attempt of this run, and a fetch must never return it.
        return (
            "sh",
            "-c",
            'set -eu; rm -rf -- "$1"; mkdir -p -- "$1"',
            "clean-loadtest-run",
            str(summary_path.parent),
        )
    if events_path is not None:
        # k6 appends to an existing console file, and a reused local run
        # directory's earlier events must not join this ledger.
        return (
            "sh",
            "-c",
            'set -eu; mkdir -p -- "$1"; rm -f -- "$2"',
            "prepare-loadtest-run",
            str(summary_path.parent),
            str(events_path),
        )
    return ("mkdir", "-p", str(summary_path.parent))


def _build_park_at_zero_command(
    *,
    request: PlatformRequest,
    target: Any,
    executor: RoleBoundCommandTaskExecutor,
    hpa: bool,
) -> Task[Any]:
    return CommandTask(
        title="Wait for the autoscaler to park the function at zero",
        argv=(
            "bash",
            "-lc",
            # The function is created with one replica. Under HPA only the
            # autoscaler taking it to zero earns the ScaledToZero condition that
            # lets it come back up; under INTERNAL the wake path is the control
            # plane's own. Either way the run asserts it starts at its floor.
            f"deadline=$((SECONDS + {_HPA_METRIC_WAIT_SECONDS})); "
            "while [ $SECONDS -lt $deadline ]; do "
            f'[ "$(sudo kubectl -n {request.namespace} get '
            f"deploy/fn-{target.name} -o jsonpath='{{.spec.replicas}}' "
            '2>/dev/null)" = 0 ] && exit 0; '
            "sleep 5; done; "
            "echo 'function never parked at zero:'; "
            f"sudo kubectl -n {request.namespace} get "
            f"deploy/fn-{target.name} || true; "
            + (
                f"sudo kubectl -n {request.namespace} describe hpa "
                f"fn-{target.name} || true; "
                if hpa
                else f"sudo kubectl -n {request.namespace} logs "
                "deploy/nanofaas-control-plane --tail=100 2>&1 | grep -i scal || true; "
            )
            + "exit 1",
        ),
        executor=executor,
        role="stack",
    )


def waits_for_parking(
    config: ScenarioConfig, backend: Backend, replica_floor: int
) -> bool:
    """Whether the run should wait for the function to be parked at zero first.

    Three conditions, and the first two used to be missing. The wait shells out
    to `kubectl`, so it means nothing off Kubernetes; and it waits for an
    autoscaler to do the parking, so it can never be satisfied on a run that has
    none. Gating on the replica floor alone was not enough because that floor is
    0 whenever HPA is off — true for plain runs and for the concurrency governor
    scenario, which is what finally tripped it: 182 seconds waiting for a
    parking that could not happen, then a failure on sudo.
    """
    return config.autoscaling and backend == "k8s" and replica_floor == 0


def _build_preflight(
    *,
    executor: RoleBoundCommandTaskExecutor,
    load_role: ExecutionRole,
    hpa: bool,
    parks_at_zero: bool,
    request: PlatformRequest,
    target: Any,
) -> Task[Any]:
    preflight: Task[Any] = CommandTask(
        title="Check k6 is usable",
        argv=("k6", "version"),
        executor=executor,
        role=load_role,
    )
    # Parking at zero is not an HPA speciality: the INTERNAL strategy is given the
    # same replica floor of 0 and scales down to it too. Without this wait the load
    # starts against a function that was never at zero, so the wake path — the
    # interesting half of scale-to-zero — goes unexercised and the run proves less
    # than it appears to.
    park_at_zero = _build_park_at_zero_command(
        request=request, target=target, executor=executor, hpa=hpa
    )
    if hpa:
        control_plane_metrics_path = (
            f"/api/v1/namespaces/{request.namespace}/services/"
            "http:control-plane:8081/proxy/actuator/prometheus"
        )
        hpa_metric_path = (
            f"/apis/external.metrics.k8s.io/v1beta1/namespaces/{request.namespace}/"
            f"nanofaas_rps?labelSelector=function%3D{target.name}"
        )
        preflight = Steps(
            title="Check HPA prerequisites",
            steps=(
                CommandTask(
                    title="Check HPA external metric is usable",
                    argv=(
                        "bash",
                        "-lc",
                        # The metric only becomes servable once Prometheus is up,
                        # has scraped the control plane (5s), and the adapter has
                        # relisted (10s) — a live run had it appear 50s after the
                        # HPA was created. Wait on a clock, not on an attempt
                        # count, and keep the loop out of `set -e`'s reach.
                        f"deadline=$((SECONDS + {_HPA_METRIC_WAIT_SECONDS})); "
                        "while [ $SECONDS -lt $deadline ]; do "
                        f"sudo kubectl get --raw {hpa_metric_path!r} "
                        ">/dev/null 2>&1 && exit 0; "
                        "sleep 2; done; "
                        "echo 'HPA external metric unavailable after "
                        f"{_HPA_METRIC_WAIT_SECONDS}s:'; "
                        f"sudo kubectl get hpa fn-{target.name} "
                        f"-n {request.namespace} || true; "
                        f"sudo kubectl -n {request.namespace} logs "
                        "deploy/nanofaas-hpa-metrics-adapter --tail=200 2>&1 "
                        "| grep -v healthz | tail -10 || true; "
                        f"sudo kubectl get --raw {control_plane_metrics_path!r} "
                        "| grep '^function_' || true; "
                        f"sudo kubectl -n {request.namespace} exec "
                        "deploy/nanofaas-prometheus -- "
                        "wget -qO- 'http://localhost:9090/api/v1/query"
                        "?query=function_dispatch_total' "
                        "|| true; "
                        f"sudo kubectl get --raw {hpa_metric_path!r} || true; exit 1",
                    ),
                    executor=executor,
                    role="stack",
                ),
                *((park_at_zero,) if parks_at_zero else ()),
                preflight,
            ),
        )
    elif parks_at_zero:
        # INTERNAL with the same replica floor of zero: no external metric to wait
        # on, but the same park to wait for.
        preflight = Steps(
            title="Check autoscaling prerequisites",
            steps=(park_at_zero, preflight),
        )
    return preflight


def build_loadtest_plan(
    config: ScenarioConfig,  # NOSONAR (S107): keyword-only inputs mix config and env
    environment: EnvironmentConfig,
    bindings: RoleBindings,
    *,
    control_plane_url: str,
    prometheus_client: PrometheusClient,
    run_dir: Path,
    remote_run_dir: Path | None = None,
    remote_repo_root: Path | None = None,
    fetcher: RemoteFileFetcher | None = None,
    repo_root: Path | None = None,
    tool_root: Path | None = None,
    stages: tuple[tuple[str, int], ...] | None = None,
    prebuilt_control_plane_image: str | None = None,
    prebuilt_function_images: Mapping[str, str] | None = None,
    script_name: str | None = None,
    k6_env_overrides: Mapping[str, str] | None = None,
    # Turns on the chart's cAdvisor scrape AND asks for what it publishes. The
    # two were separate, and a caller that enabled one without the other got a
    # scrape nobody read, or nothing at all.
    container_metrics: bool = False,
    observed_modules: tuple[str, ...] = (),
    snapshot_lead_seconds: float | None = None,
    heap_metrics_required: bool = True,
    function_concurrency: int | None = None,
    function_queue_size: int | None = None,
    before_load: Callable[[Platform], Resource[None]] | None = None,
    helm_values_overrides: Mapping[str, str] | None = None,
    k6_events: bool = False,
    # Requests and limits per function name, for a caller that declares them
    # outside concurrency control; applied exactly as returned.
    function_resources: Callable[[str], dict[str, dict[str, float]]] | None = None,
    function_ledger: Path | None = None,
) -> Workflow:
    """Compile the loadtest scenario into a Sonata workflow.

    Two halves. The platform — build, push, install the chart, register the
    functions — is `add_platform`, the same code `validate` uses; the legacy
    version reached into the validate module for `k8s_deployment_specs` to get
    it. The load itself is one composite, assembled here because it needs the
    k6 runner, the Prometheus client and the run directory, none of which
    belong in the task catalogue.

    The last three arguments exist so a plan built on top of this one can supply
    its own load shape without adding a case here. Every experiment that needed a
    different script used to add a branch to `load_script_name`, `_default_stages`
    and `k6_environment` at once, which put knowledge of each experiment into the
    code shared by all of them.
    """
    require_recipe_environment(config, environment)
    backend = _validate_loadtest(config, environment)
    if config.recipe_profile is not None and (
        prebuilt_control_plane_image is not None or prebuilt_function_images is not None
    ):
        raise ValueError("recipeProfile cannot be combined with prebuilt images")
    hpa, replica_floor, scaling_config = _autoscaling_setup(config)
    scaling_config = scaling_config or concurrency_control_setup(config)
    root = repo_root or Path.cwd()
    function_runtime = config.load_profile == "function-runtime"
    container_metrics = container_metrics or function_runtime
    if function_runtime:
        snapshot_lead_seconds = 0.0
    # Recipe builds use the catalog for workload definitions and payloads only.
    catalog = configured_functions_root() if backend == "container" else None
    if config.recipe_profile and (root / "bom.yaml").is_file() and not catalog:
        raise ValueError(
            "Set NANOFAAS_FUNCTIONS_ROOT to the functions checkout in bom.yaml"
        )
    functions, functions_prebuilt = _resolve_functions(
        config,
        catalog or repo_root,
        tool_root,
        scaling_config,
        prebuilt_function_images,
        concurrency=(config.fixed_concurrency or CONCURRENCY_CEILING)
        if config.concurrency_control
        else 4,
        resources_for=(
            (lambda name: concurrency_function_resources(config, name))
            if config.concurrency_control
            else function_resources
        ),
        function_concurrency=function_concurrency,
        function_queue_size=function_queue_size,
    )
    target = functions[0]
    dedicated = "loadgen" in environment.roles
    remote = environment.provider != "local"
    # Where the repository lives on the VM, when the caller did not say. The Helm
    # chart is otherwise passed as the relative "deploy/helm/nanofaas", resolved
    # against the executor's default working directory — and that default is the
    # checkout only on multipass, the home directory on Azure and Proxmox. There
    # it failed with "Error: repo deploy not found", helm having read the first
    # path segment as a chart repository name.
    if remote and remote_repo_root is None and environment.provider != "external":
        remote_repo_root = Path(
            remote_project_dir(vm_request_for_role(environment, "stack"))
        )
    k6_events = k6_events or config.load_profile in (
        "mixed",
        "function-runtime",
        "openloop",
    )
    script_path, summary_path = _resolve_script_and_summary(
        config,
        environment,
        remote=remote,
        dedicated=dedicated,
        remote_run_dir=remote_run_dir,
        run_dir=run_dir,
        script_name=script_name,
    )
    events_path = summary_path.parent / "k6-events.jsonl" if k6_events else None
    additional_modules = (
        ("async-queue", "build-metadata")
        if function_runtime
        else _additional_modules(config.autoscaling, hpa, config.concurrency_control)
    )
    request = _build_platform_request(
        backend=backend,
        build=config.build,
        functions=functions,
        additional_modules=additional_modules,
        functions_prebuilt=functions_prebuilt,
        prebuilt_control_plane_image=prebuilt_control_plane_image,
        root=root,
        remote_repo_root=remote_repo_root,
        hpa=hpa,
        container_metrics=container_metrics,
        control_plane_resources=_control_plane_resources(config),
        concurrency_total_budget=concurrency_budget(config),
    )
    if helm_values_overrides:
        request = replace(
            request,
            helm_values=(
                *request.helm_values,
                *helm_set_args(dict(helm_values_overrides)),
            ),
        )
    if backend == "containerd":
        request = replace(
            request, containerd_maven_repository=repository_for_build(environment)
        )
    request = replace(request, function_ledger=function_ledger)
    load_role: ExecutionRole = "loadgen" if dedicated else "stack"
    executor = RoleBoundCommandTaskExecutor(bindings)
    rootless_run = (
        run_for_environment(root, environment) if backend == "containerd" else None
    )
    if config.recipe_profile is not None:
        binding, platform_requires = _recipe_container_platform(
            config,
            executor=executor,
            root=root,
            run_dir=run_dir,
            functions=functions,
            additional_modules=additional_modules,
        )
        request = replace(request, recipe=binding)
    else:
        platform_requires = _build_platform_requires(
            backend,
            executor,
            root,
            additional_modules,
            shared_cpuset(config),
            concurrency_budget(config),
            config.control_plane_runtime == "native",
            control_plane_image=prebuilt_control_plane_image,
            rootless_run=rootless_run,
        )
    run_k6 = _build_run_k6(
        executor=executor,
        load_role=load_role,
        control_plane_url=control_plane_url,
        script_path=script_path,
        summary_path=summary_path,
        target=target,
        stages=stages,
        config=config,
        env_overrides=k6_env_overrides,
        remote=environment.provider != "local",
        payload_path=payload_corpus_path(
            config,
            catalog or root,
            config.functions[0],
            destination_root=(
                Path(environment.target(load_role).remote_home) / "nanolab-catalog"
                if environment.provider != "local"
                else None
            ),
        ),
        events_path=events_path,
    )
    watcher, replica_probe = _build_replica_watcher(
        config=config,
        backend=backend,
        bindings=bindings,
        control_plane_url=control_plane_url,
        target=target,
        request=request,
    )
    concurrency_watcher = _build_concurrency_watcher(
        config=config,
        control_plane_url=control_plane_url,
        target=target,
    )
    concurrency_watchers = _build_concurrency_watchers(
        config=config,
        control_plane_url=control_plane_url,
        functions=functions,
    )
    after = _build_steps_after(
        remote=remote,
        executor=executor,
        summary_path=summary_path,
        run_dir=run_dir,
        fetcher=fetcher,
        watcher=watcher,
        concurrency_watcher=concurrency_watcher,
        concurrency_watchers=concurrency_watchers,
        completion_latency=config.completion_latency,
        function_runtime=function_runtime,
        fixed_concurrency=config.fixed_concurrency,
        replica_probe=replica_probe,
        bindings=bindings,
        request=request,
        target=target,
        replica_floor=replica_floor,
        prometheus_client=prometheus_client,
        # Due funzioni, non il governor, sono la ragione per raccogliere il
        # vicino: un run che ne serve due e registra i contatori di piattaforma
        # per una sola lascia meta' del carico senza spiegazione. Il confronto
        # fra build non ha governor per progetto, e proprio li' una cella ha
        # riportato il 30% di richieste HTTP fallite con lo 0,3% di rifiuti
        # sull'unica funzione osservata.
        neighbour=neighbour_name(config) if len(config.functions) >= 2 else None,
        drain_minutes=config.drain_minutes,
        management_url=management_url_for(backend, control_plane_url),
        concurrency_report=_build_concurrency_report(config, run_dir),
        container_functions=tuple(config.functions) if container_metrics else None,
        observed_modules=observed_modules or additional_modules,
        hpa_metrics=hpa,
        snapshot_lead_seconds=snapshot_lead_seconds,
        heap_metrics_required=heap_metrics_required,
        rootless_run=rootless_run,
    )
    if request.recipe is not None:
        binding = request.recipe
        if binding.project is None:
            raise ValueError("Container recipe load test requires a Compose project")
        after = [
            RecordRecipeImageTask(
                command=RecipeImageCheckTask(
                    binding.distribution,
                    executor=executor,
                    run_dir=binding.run_dir,
                    project=binding.project,
                    cwd=root,
                    function=(function.name, *binding.functions[function.name]),
                ),
            )
            for function in request.functions
        ] + after
    if config.load_profile in ("mixed", "function-runtime", "openloop"):
        after.insert(
            next(
                i for i, task in enumerate(after) if isinstance(task, EvaluateGateTask)
            ),
            WriteMixedHttpAccountingTask(run_dir),
        )
    prepare_argv = prepare_run_directory_argv(
        summary_path, remote=remote, events_path=events_path
    )
    preflight = _build_preflight(
        executor=executor,
        load_role=load_role,
        hpa=hpa,
        parks_at_zero=waits_for_parking(config, backend, replica_floor),
        request=request,
        target=target,
    )

    if config.completion_latency:
        preflight = Steps(
            title="Check completion telemetry before load",
            steps=(
                preflight,
                PrometheusScrapeCheckTask(
                    title="Check completion histograms are exposed",
                    url=management_base_url(control_plane_url) + "/actuator/prometheus",
                    executor=executor,
                    role=load_role,
                    expect=(
                        "function_completion_latency_ms_seconds_bucket",
                        "function_completion_latency_ms_seconds_count",
                    ),
                ),
            ),
        )

    return build_loadtest_workflow(
        request,
        bindings,
        cwd=root,
        requires=platform_requires,
        control_plane_process=(
            (
                lambda: control_plane_resource(
                    rootless_run,
                    executor=executor,
                    role="stack",
                    requires=platform_requires,
                    cpuset_cores=(
                        CONCURRENCY_FUNCTION_CPUS if shared_cpuset(config) else 0
                    ),
                    budget=concurrency_budget(config),
                    # As Helm sets it on k8s: the thresholds require its series.
                    metrics_profile="advanced",
                )
            )
            if rootless_run is not None
            else None
        ),
        local_endpoint=control_plane_url,
        before_load=before_load,
        load=loadtest_composite(
            preflight=preflight,
            prepare=CommandTask(
                title="Prepare the run directory",
                argv=prepare_argv,
                executor=executor,
                role=load_role,
                semantic_key="nanolab.loadtest.prepare-run-directory:v1",
            ),
            run_k6=RunK6Task(
                run_k6=run_k6,
                evidence=tuple(
                    FetchVmResults(
                        task_id="",
                        title=title,
                        fetcher=cast(RemoteFileFetcher, fetcher),
                        remote_source=str(path),
                        local_dest=run_dir,
                    )
                    for title, path in (
                        ("Fetch k6 events", events_path),
                        ("Fetch k6 results", summary_path),
                    )
                    if remote and path is not None
                ),
                # One sampler slot, and the two never coexist: a concurrency run
                # pins the replica count, an autoscaling run does not govern
                # concurrency.
                watcher=_sampler(
                    config,
                    run_dir,
                    watcher or concurrency_watchers or concurrency_watcher,
                ),
                initial_replicas=(
                    VerifyInitialAutoscalingReplicas(
                        replica_probe, expected_replicas=replica_floor
                    )
                    if replica_probe is not None
                    else None
                ),
            ),
            steps_after_run=tuple(after),
        ),
    )


class _AsResult:
    """Adapt a plain summary to the `.result` attribute WriteLoadtestSummary reads.

    That class takes the verifier object and reads `.result` off it. Here the
    numbers arrive as a value through the composite, so this hands them over in
    the shape it expects rather than changing a class three workflows share.
    """

    def __init__(self, result: Any) -> None:
        self.result = result
