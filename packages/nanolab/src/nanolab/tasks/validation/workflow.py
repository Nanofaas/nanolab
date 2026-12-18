"""The validate workflow: stand the platform up, then probe what it deployed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import gettempdir
from typing import Any, cast
from uuid import uuid4

from sonata_engine import Resource, Steps, Task, Workflow
from sonata_tasks.command import CommandTask
from sonata_tasks.execution.bindings import (
    CommandTaskExecutor,
    RoleBindings,
    RoleBoundCommandTaskExecutor,
)
from sonata_tasks.execution.models import CommandOptions
from sonata_tasks.http import endpoint_argv

from nanolab.core.deployment import LOCAL_CONTROL_PLANE_API_PORT
from nanolab.tasks.compose import DockerComposeProject
from nanolab.tasks.containerd_rootless import RootlessRun
from nanolab.tasks.http_function import (
    HttpExecutionSuccessTask,
    HttpFunctionContractTask,
    HttpFunctionEnqueueTask,
    HttpFunctionExpectation,
    HttpFunctionInvokeTask,
)
from nanolab.tasks.k6 import K6Task
from nanolab.tasks.loadtest.models import K6Config
from nanolab.tasks.metrics import PrometheusMinimumCheckTask
from nanolab.tasks.platform import (
    PlatformFunction,
    PlatformRequest,
    add_platform,
)
from nanolab.tasks.recipes.containerd import RecipeContainerdImageCheckTask
from nanolab.tasks.recipes.kubernetes import (
    MinikubeTarget,
    RecipeKubernetesImageCheckTask,
)
from nanolab.tasks.recipes.validation import (
    RecipeImageCheckTask,
    RecipeMetadataCheckTask,
)
from nanolab.tasks.resources import (
    ContainerdResourceCheckTask,
    ContainerResourceCheckTask,
    K8sResourceCheckTask,
)
from nanolab.tasks.validation.native_kubernetes import NativeKubernetesLifecycleTask
from nanolab.tasks.validation.recovery import (
    ContainerdPersistentRecoveryTask,
    ContainerPersistentRecoveryTask,
    KubernetesPersistentRecoveryTask,
)

# `validate` is the platform half plus a question asked of it: does the function
# answer, and did the limits it declared reach the object that runs it.
ValidateFunction = PlatformFunction


@dataclass(frozen=True, slots=True)
class EnvelopeCheck:
    """One externally visible HTTP envelope expected from a registered function."""

    function_name: str
    payload: str
    expectation: HttpFunctionExpectation
    headers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AsyncCheck:
    """One async invocation whose execution output must match the function contract.

    `payload_name` distinguishes the payloads a function carries and seeds a
    stable idempotency key, so two cases of one function never collide.
    """

    function_name: str
    payload: str
    expected_output: object
    payload_name: str


@dataclass(frozen=True, slots=True)
class ValidateWorkflowRequest(PlatformRequest):
    """The common platform request plus the K8s-only queue probe."""

    queue_probe: PlatformFunction | None = None
    extended_k8s_checks: bool = False
    queue_burst_script: Path | None = None
    retry_backoff_assets: Path | None = None
    envelope_checks: tuple[EnvelopeCheck, ...] = ()
    async_checks: tuple[AsyncCheck, ...] = ()
    persistent_recovery: bool = False
    recovery_project: DockerComposeProject | None = None
    rootless_run: RootlessRun | None = None
    native_assets: Path | None = None


def _queue_summary_path(request: ValidateWorkflowRequest, run_id: str) -> Path:
    recipe = request.recipe
    if recipe is None:
        return Path(f"{run_id}-k8s-queue-burst.json")
    if recipe.remote_root is not None:
        return Path(str(recipe.remote_root)) / "k8s-queue-burst.json"
    return recipe.run_dir / "k8s-queue-burst.json"


def _inspection_task(
    request: ValidateWorkflowRequest,
    function: PlatformFunction,
    executor: CommandTaskExecutor,
    cwd: Path | None,
) -> Task[Any]:
    """Read the object the backend created and assert the declared limits reached it.

    Deliberately asks the backend, not the control plane: the control plane would
    report what it was told, while the point of this check is that the values
    landed on the real Deployment or container.
    """
    if request.backend == "k8s":
        return K8sResourceCheckTask(
            deployment=f"fn-{function.name}",
            namespace=request.namespace,
            resources=function.resources,
            executor=executor,
            role=request.role,
            cwd=cwd,
        )
    if request.backend == "containerd":
        if request.rootless_run is None:
            raise ValueError("containerd validation requires a rootless run")
        return ContainerdResourceCheckTask(
            function=function.name,
            replica=1,
            resources=function.resources,
            run=request.rootless_run,
            executor=executor,
            role=request.role,
            cwd=cwd,
        )
    return ContainerResourceCheckTask(
        function=function.name,
        replica=1,
        resources=function.resources,
        executor=executor,
        role=request.role,
        cwd=cwd,
    )


def build_validate_workflow(  # NOSONAR (S3776): assembly mirrors the execution graph
    # ValidateWorkflowRequest, not PlatformRequest: this reads queue_probe,
    # extended_k8s_checks and queue_burst_script, none of which exist on the
    # base. Every caller already passes the subclass — the wider annotation only
    # hid that from the checker.
    request: ValidateWorkflowRequest,
    bindings: RoleBindings,
    *,
    workflow_id: str = "validate",
    cwd: Path | None = None,
    control_plane_process: Callable[[], Resource[Any]] | None = None,
    local_endpoint: str = f"http://127.0.0.1:{LOCAL_CONTROL_PLANE_API_PORT}",
    requires: tuple[Resource[Any], ...] = (),
) -> Workflow:
    """Build the validate workflow: build, deploy, register, invoke, inspect.

    The legacy version was three functions — tasks, cleanup, and a separate k8s
    deployment list — and the caller had to remember to run the cleanup. Here the
    teardown is the release half of the resources, which the compiler places
    itself, runs in reverse, and runs even when something fails.

    `control_plane_process` supplies the container backend's local control plane;
    it is a factory rather than a resource so a k8s run never constructs one.
    """
    executor = RoleBoundCommandTaskExecutor(bindings)
    workflow = Workflow(workflow_id=workflow_id)
    run_id = uuid4().hex
    endpoint_overrides: dict[str, str] = {}
    platform_request = (
        replace(request, functions=(*request.functions, request.queue_probe))
        if request.queue_probe is not None
        else request
    )
    platform = add_platform(
        workflow,
        platform_request,
        executor=executor,
        cwd=cwd,
        control_plane_process=control_plane_process,
        local_endpoint=local_endpoint,
        requires=requires,
        endpoint_overrides=endpoint_overrides
        if request.recipe is not None and request.backend == "k8s"
        else None,
    )

    if request.recipe is not None:
        binding = request.recipe
        workflow.add(
            RecipeMetadataCheckTask(
                binding.distribution,
                executor=executor,
                run_dir=binding.run_dir,
                endpoint=platform.endpoint,
                role=request.role,
            ),
            requires=(*requires, *platform.resources, binding.distribution),
        )
        if request.backend == "k8s":
            workflow.add(
                RecipeKubernetesImageCheckTask(
                    binding.distribution,
                    namespace=request.namespace,
                    deployment="nanofaas-control-plane",
                    component=("control-plane", "control-plane", "java"),
                    executor=executor,
                    role=request.role,
                    run_dir=binding.run_dir,
                    target=cast(Resource[MinikubeTarget] | None, binding.target),
                ),
                requires=(
                    *requires,
                    *platform.resources,
                    binding.distribution,
                    *((binding.target,) if binding.target is not None else ()),
                ),
            )
        elif request.backend == "container":
            if binding.project is None:
                raise ValueError(
                    "Container recipe validation requires a Compose project"
                )
            workflow.add(
                RecipeImageCheckTask(
                    binding.distribution,
                    executor=executor,
                    run_dir=binding.run_dir,
                    project=binding.project,
                    cwd=cwd or Path.cwd(),
                ),
                requires=(*requires, *platform.resources, binding.distribution),
            )

    def check_k8s_image(function: PlatformFunction, registered: Resource[Any]) -> None:
        binding = request.recipe
        if binding is None:
            raise ValueError("Kubernetes image verification needs a recipe")
        recipe_name, sdk = binding.functions[function.name]
        kind = "service" if function.name in binding.services else "function"
        workflow.add(
            RecipeKubernetesImageCheckTask(
                binding.distribution,
                namespace=request.namespace,
                deployment=f"fn-{function.name}",
                component=(kind, recipe_name, sdk),
                executor=executor,
                role=request.role,
                run_dir=binding.run_dir,
                target=cast(Resource[MinikubeTarget] | None, binding.target),
            ),
            requires=(
                *requires,
                registered,
                binding.distribution,
                *((binding.target,) if binding.target is not None else ()),
            ),
        )

    for function, registered in zip(
        request.functions, platform.functions, strict=False
    ):
        if request.persistent_recovery:
            if request.backend == "containerd" and request.rootless_run is not None:
                recovery = ContainerdPersistentRecoveryTask(
                    name=function.name,
                    payload=function.payload,
                    run=request.rootless_run,
                    endpoint=platform.endpoint,
                    executor=executor,
                    role=request.role,
                    cwd=cwd,
                )
            elif (
                request.backend == "container" and request.recovery_project is not None
            ):
                recovery = ContainerPersistentRecoveryTask(
                    name=function.name,
                    payload=function.payload,
                    project=request.recovery_project,
                    endpoint=platform.endpoint,
                    executor=executor,
                    role=request.role,
                    cwd=cwd,
                )
            else:
                recovery = KubernetesPersistentRecoveryTask(
                    name=function.name,
                    payload=function.payload,
                    namespace=request.namespace,
                    endpoint=platform.endpoint,
                    executor=executor,
                    role=request.role,
                    cwd=cwd,
                )
            workflow.add(
                recovery,
                requires=(*requires, *platform.resources, registered),
            )
            continue
        workflow.add(
            HttpFunctionInvokeTask(
                function.name,
                payload=function.payload,
                endpoint=platform.endpoint,
                executor=executor,
                role=request.role,
                cwd=cwd,
            ),
            requires=(*requires, *platform.resources, registered),
        )
        if request.recipe is not None:
            binding = request.recipe
            recipe_name, sdk = binding.functions[function.name]
            if request.backend == "k8s":
                check_k8s_image(function, registered)
            elif request.backend == "containerd":
                if request.rootless_run is None:
                    raise ValueError("Containerd recipe requires a rootless run")
                workflow.add(
                    RecipeContainerdImageCheckTask(
                        binding.distribution,
                        function=(function.name, recipe_name, sdk),
                        run=request.rootless_run,
                        executor=executor,
                        role=request.role,
                        run_dir=binding.run_dir,
                        cwd=cwd,
                    ),
                    requires=(*requires, registered, binding.distribution),
                )
            elif request.backend == "container":
                if binding.project is None:
                    raise ValueError(
                        "Container recipe validation requires a Compose project"
                    )
                workflow.add(
                    RecipeImageCheckTask(
                        binding.distribution,
                        executor=executor,
                        run_dir=binding.run_dir,
                        project=binding.project,
                        cwd=cwd or Path.cwd(),
                        function=(function.name, recipe_name, sdk),
                        kind="service"
                        if function.name in binding.services
                        else "function",
                    ),
                    requires=(*requires, registered, binding.distribution),
                )
        workflow.add(
            _inspection_task(request, function, executor, cwd),
            requires=(*requires, registered),
        )
        if request.backend == "k8s" and request.extended_k8s_checks:
            workflow.add(
                Steps(
                    title=f"Verify async lifecycle of {function.name}",
                    steps=(
                        HttpFunctionEnqueueTask(
                            function.name,
                            payload=function.payload,
                            endpoint=platform.endpoint,
                            executor=executor,
                            role=request.role,
                            idempotency_key=f"{function.name}-idempotent",
                            title=f"Enqueue {function.name}",
                            cwd=cwd,
                        ),
                        HttpFunctionEnqueueTask(
                            function.name,
                            payload=function.payload,
                            endpoint=platform.endpoint,
                            executor=executor,
                            role=request.role,
                            idempotency_key=f"{function.name}-idempotent",
                            match_upstream=True,
                            title=f"Repeat enqueue {function.name}",
                            cwd=cwd,
                        ),
                        HttpExecutionSuccessTask(
                            endpoint=platform.endpoint,
                            executor=executor,
                            role=request.role,
                            cwd=cwd,
                        ),
                    ),
                ),
                requires=(*requires, *platform.resources, registered),
            )
            workflow.add(
                PrometheusMinimumCheckTask(
                    url=platform.endpoint,
                    minimums=(
                        ("function_enqueue_total", {"function": function.name}, 1),
                        ("function_success_total", {"function": function.name}, 1),
                    ),
                    executor=executor,
                    role=request.role,
                    title=f"Check metrics for {function.name}",
                    cwd=cwd,
                ),
                requires=(*requires, *platform.resources, registered),
            )
    registered_by_name = {
        function.name: registered
        for function, registered in zip(
            request.functions, platform.functions, strict=False
        )
    }
    for check in request.envelope_checks:
        try:
            registered = registered_by_name[check.function_name]
        except KeyError as error:
            raise ValueError(
                f"envelope check references unknown function {check.function_name!r}"
            ) from error
        workflow.add(
            HttpFunctionContractTask(
                check.function_name,
                payload=check.payload,
                headers=check.headers,
                expectation=check.expectation,
                endpoint=platform.endpoint,
                executor=executor,
                role=request.role,
                cwd=cwd,
            ),
            requires=(*requires, *platform.resources, registered),
        )
    for check in request.async_checks:
        try:
            registered = registered_by_name[check.function_name]
        except KeyError as error:
            raise ValueError(
                f"async check references unknown function {check.function_name!r}"
            ) from error
        workflow.add(
            Steps(
                title=(
                    f"Verify async execution of {check.function_name}"
                    f" ({check.payload_name})"
                ),
                steps=(
                    HttpFunctionEnqueueTask(
                        check.function_name,
                        payload=check.payload,
                        endpoint=platform.endpoint,
                        executor=executor,
                        role=request.role,
                        idempotency_key=f"{check.function_name}-{check.payload_name}",
                        title=f"Enqueue {check.function_name} ({check.payload_name})",
                        cwd=cwd,
                    ),
                    HttpExecutionSuccessTask(
                        endpoint=platform.endpoint,
                        executor=executor,
                        role=request.role,
                        expected_output=check.expected_output,
                        cwd=cwd,
                    ),
                ),
            ),
            requires=(*requires, *platform.resources, registered),
        )
    if request.queue_probe is not None:
        queue_registered = platform.functions[len(request.functions)]
        workflow.add(
            HttpFunctionInvokeTask(
                request.queue_probe.name,
                payload=request.queue_probe.payload,
                endpoint=platform.endpoint,
                executor=executor,
                role=request.role,
                cwd=cwd,
            ),
            requires=(*requires, *platform.resources, queue_registered),
        )
        if (
            request.backend == "k8s"
            and request.recipe is not None
            and request.queue_probe.name in request.recipe.services
        ):
            check_k8s_image(request.queue_probe, queue_registered)
        if request.queue_burst_script is not None:
            workflow.add(
                CommandTask(
                    title="Check k6 is usable",
                    argv=("k6", "version"),
                    executor=executor,
                    role=request.role,
                ),
                requires=(*requires, *platform.resources, queue_registered),
            )
            workflow.add(
                K6Task(
                    K6Config(
                        script_path=request.queue_burst_script,
                        target_url=platform.endpoint,
                        summary_output_path=_queue_summary_path(request, run_id),
                        vus=12,
                        duration="2s",
                        env={
                            "NANOFAAS_FUNCTION": request.queue_probe.name,
                            "NANOFAAS_PAYLOAD": request.queue_probe.payload,
                        },
                    ),
                    executor=executor,
                    role=request.role,
                    title="Burst the synchronous queue",
                    cwd=cwd,
                    require_pass=True,
                ),
                requires=(*requires, *platform.resources, queue_registered),
            )
    if request.retry_backoff_assets is not None:
        assets = request.retry_backoff_assets
        image = request.functions[0].image
        namespace = request.namespace
        workflow.add(
            CommandTask(
                title="Replay retry backoff immediate ready and warm bursts",
                semantic_key=f"retry-backoff-burst:{image}:{namespace}",
                argv=endpoint_argv(
                    platform.endpoint,
                    lambda endpoint: (
                        "python3",
                        str(assets / "retry_backoff_burst.py"),
                        "--validate-candidate",
                        "--url",
                        endpoint,
                        "--namespace",
                        namespace,
                        "--image",
                        image,
                        "--out",
                        str(Path(gettempdir()) / f"nanolab-retry-burst-{run_id}"),
                    ),
                ),
                executor=executor,
                role=request.role,
                options=CommandOptions(cwd=cwd),
            ),
            requires=(*requires, *platform.resources, platform.functions[0]),
        )
        workflow.add(
            CommandTask(
                title="Record upstream retry hint attempts",
                semantic_key="retry-hint-probe-v1",
                argv=endpoint_argv(
                    platform.endpoint,
                    lambda endpoint: (
                        "python3",
                        str(assets / "retry_hint_probe.py"),
                        "--validate-candidate",
                        "--url",
                        endpoint,
                        "--out",
                        str(Path(gettempdir()) / f"nanolab-retry-hint-{run_id}"),
                    ),
                ),
                executor=executor,
                role=request.role,
                options=CommandOptions(cwd=cwd),
            ),
            requires=(*requires, *platform.resources, platform.functions[0]),
        )
    if request.backend == "k8s" and request.recipe is not None:
        binding = request.recipe
        function = request.functions[0]
        workflow.add(
            NativeKubernetesLifecycleTask(
                binding.distribution,
                namespace=request.namespace,
                function=function,
                endpoint=platform.endpoint,
                executor=executor,
                role=request.role,
                run_dir=binding.run_dir,
                function_component=binding.functions[function.name],
                target=cast(Resource[MinikubeTarget] | None, binding.target),
                assets=request.native_assets,
                remote_root=binding.remote_root,
                endpoint_overrides=endpoint_overrides,
            ),
            requires=(
                *requires,
                *platform.resources,
                platform.functions[0],
                binding.distribution,
                *((binding.target,) if binding.target is not None else ()),
            ),
        )
    return workflow
