"""The offload workflow: one hop from an edge control plane to a cloud one."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from sonata_engine import Resource, Steps, Workflow
from sonata_tasks.execution.bindings import (
    CommandTaskExecutor,
    RoleBindings,
    RoleBoundCommandTaskExecutor,
)

from nanolab.tasks.function import Ownership
from nanolab.tasks.http_function import (
    HttpFunctionDeleteTask,
    HttpFunctionInvokeTask,
    HttpStatusCheckTask,
)
from nanolab.tasks.metrics import PrometheusScrapeCheckTask
from nanolab.tasks.platform import PlatformFunction, PlatformRequest, add_platform

OFFLOAD_HEADER = "X-NanoFaaS-Offloaded"


def edge_copy(function: PlatformFunction) -> PlatformFunction:
    """Return the edge's copy: a LOCAL function whose every invocation proxies."""
    return replace(function, execution_mode="LOCAL", offload={"mode": "always"})


@dataclass(frozen=True, slots=True)
class OffloadWorkflowRequest:
    """Everything the offload workflow needs that is not an executor.

    The endpoints are plain strings rather than resource values: both control
    planes are local processes on ports fixed before anything runs, unlike a
    Helm release whose address exists only once its Service does.
    """

    functions: tuple[PlatformFunction, ...]
    cloud_endpoint: str
    edge_endpoint: str
    edge_management: str

    def __post_init__(self) -> None:
        """Reject a request with no functions to offload."""
        if not self.functions:
            raise ValueError("offload workflow requires at least one function")


def _no_local_fallback(
    function: PlatformFunction,
    request: OffloadWorkflowRequest,
    executor: CommandTaskExecutor,
    cwd: Path | None,
) -> Steps:
    """Remove the remote function, then require the edge to answer 502.

    One unit, two steps: the delete is only meaningful as the setup for the
    status check, and selecting it alone would leave the cloud without the
    function and assert nothing. A 200 here would mean the edge quietly computed
    the answer itself — the single hop with no local fallback is the contract.
    """
    return Steps(
        title=f"Verify {function.name} has no local fallback",
        steps=(
            HttpFunctionDeleteTask(
                function.name,
                endpoint=request.cloud_endpoint,
                executor=executor,
                role="host",
                cwd=cwd,
            ),
            HttpStatusCheckTask(
                url=f"{request.edge_endpoint}/v1/functions/{function.name}:invoke",
                expected_status=502,
                payload=function.payload,
                executor=executor,
                role="host",
                title=f"Expect 502 for {function.name}",
                cwd=cwd,
            ),
        ),
    )


def build_offload_workflow(
    request: OffloadWorkflowRequest,
    bindings: RoleBindings,
    *,
    cloud: Callable[[], Resource[Any]],
    edge: Callable[[], Resource[Any]],
    workflow_id: str = "offload",
    cwd: Path | None = None,
    push_function_images: bool = False,
    requires: tuple[Resource[Any], ...] = (),
) -> Workflow:
    """Build the offload workflow: two control planes, one hop, three assertions.

    The cloud runs the function; the edge registers it as LOCAL with
    `offload.mode=always`, so every invocation has to come back proxied. The
    legacy version started both control planes by taking the rendered specs
    apart — filtering the two start ids out, building the rest, then inserting
    resources back at the indices they had occupied — and kept the deletes in a
    cleanup list the caller had to remember. Both are resources here.

    `cloud` and `edge` are factories because the processes belong to whoever
    knows where the jar is and which ports are free, not to this package.
    """
    executor = RoleBoundCommandTaskExecutor(bindings)
    workflow = Workflow(workflow_id=workflow_id)
    # The same platform offload-loadtest and B4 use, once per side: the cloud
    # builds the jar and the images and runs the function; the edge reuses the
    # jar and registers the copy that must proxy.
    cloud_side = add_platform(
        workflow,
        PlatformRequest(
            backend="container",
            functions=request.functions,
            additional_modules=("offload",),
            push_function_images=push_function_images,
            label="cloud",
        ),
        executor=executor,
        cwd=cwd,
        control_plane_process=cloud,
        local_endpoint=request.cloud_endpoint,
        requires=requires,
    )
    edge_side = add_platform(
        workflow,
        PlatformRequest(
            backend="container",
            functions=tuple(edge_copy(function) for function in request.functions),
            build_images=False,
            label="edge",
        ),
        executor=executor,
        cwd=cwd,
        control_plane_process=edge,
        local_endpoint=request.edge_endpoint,
    )
    planes = (*cloud_side.resources, *edge_side.resources)
    sides: dict[str, tuple[Resource[Ownership], ...]] = {}
    for function, *registered in zip(
        request.functions, cloud_side.functions, edge_side.functions, strict=True
    ):
        workflow.add(
            HttpFunctionInvokeTask(
                function.name,
                payload=function.payload,
                endpoint=request.edge_endpoint,
                executor=executor,
                role="host",
                require_header=OFFLOAD_HEADER,
                cwd=cwd,
            ),
            requires=(*planes, *registered),
        )
        workflow.add(
            PrometheusScrapeCheckTask(
                url=f"{request.edge_management}/actuator/prometheus",
                executor=executor,
                role="host",
                expect=(
                    f'nanofaas_offload_total{{function="{function.name}",trigger="eager"}}',
                ),
                reject=("nanofaas_offload_failure_total",),
                title=f"Verify {function.name} was offloaded eagerly",
                cwd=cwd,
            ),
            requires=(*planes, *registered),
        )
        sides[function.name] = tuple(registered)

    # Last, and only for the first function: it deletes the remote copy, so
    # nothing after it could still be offloaded. It declares that function's
    # registrations so the compiler keeps them alive until it has run — without
    # that, the releases land first and the edge answers 404 instead of 502.
    probe = request.functions[0]
    workflow.add(
        _no_local_fallback(probe, request, executor, cwd),
        requires=(*planes, *sides[probe.name]),
    )
    return workflow
