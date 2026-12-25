"""Compose frozen soak resources independently of source preparation and plans."""

import re
import time
from collections.abc import Iterable
from http.client import HTTPException
from pathlib import Path
from typing import Any, Protocol, cast

from sonata_engine import JournalConfig, Resource, Task, Workflow
from sonata_tasks.execution.bindings import RoleBindings, RoleBoundCommandTaskExecutor

from nanolab.tasks.compose import DockerComposeProject, isolated_compose_resource
from nanolab.tasks.platform import PlatformRequest, add_platform
from nanolab.tasks.resource_tasks import resource_of
from nanolab.tasks.soak.collector import collect_http
from nanolab.tasks.soak.owned_functions import journaled_function_resource
from nanolab.tasks.soak.retention import CleanupState, journaled_compose_resource
from nanolab.tasks.soak.teardown import LocalCleanupCommands


class _MeasurementControl(Protocol):
    observer: Any

    def stop_observer(self) -> None: ...


def wait_for_roles(endpoints: Iterable[str | None], *, timeout_s: float = 60) -> None:
    """Return once every role answers; Compose waits for the control plane only."""
    deadline = time.monotonic() + timeout_s
    for endpoint in filter(None, endpoints):
        while True:
            try:
                collect_http(endpoint, 3)
                break
            except (OSError, HTTPException) as error:
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"{endpoint} did not answer: {error}") from error
                time.sleep(0.2)


def compose_frozen_soak_workflow(
    request: PlatformRequest,
    bindings: RoleBindings,
    *,
    project: DockerComposeProject,
    measurement: Task[Any],
    api_endpoint: str,
    ownership: Resource[Any],
    role_endpoints: Iterable[str | None],
    cwd: Path,
    workflow_id: str = "soak",
    release_timeout_s: float = 60.0,
) -> Workflow:
    """Compose an already frozen deployment using the real platform resources.

    The caller must supply a run-owned Compose file using the frozen control
    plane digest and effective limits, and an exclusive endpoint lease resource.
    This lower-level entry does not perform source preparation or certify it.
    """
    if request.backend != "container" or project.build:
        raise ValueError("soak requires container Compose with builds disabled")
    if (
        request.build_images
        or request.build_control_plane
        or request.push_function_images
    ):
        raise ValueError("no image build or publication is allowed after freeze")
    references = [
        request.control_plane_image,
        *(item.image for item in request.functions),
    ]
    if any(
        not isinstance(ref, str)
        or re.fullmatch(r"[^\s@]+@sha256:[a-f0-9]{64}", ref) is None
        for ref in references
    ):
        raise ValueError("every deployed application image requires a frozen digest")
    executor = RoleBoundCommandTaskExecutor(bindings)
    from nanolab.tasks.soak.runtime import capture_function_owner, verify_function_owner

    project_file = project.file if project.file.is_absolute() else cwd / project.file
    cleanup_state = CleanupState(
        JournalConfig(path=project_file.absolute().parent / "cleanup.jsonl")
    )

    cleanup_command = LocalCleanupCommands(
        project_file.absolute().parent,
        timeout_s=release_timeout_s,
        artifact_limit=8 * 1024 * 1024,
    )
    workflow = Workflow(workflow_id=workflow_id)
    compose = isolated_compose_resource(
        project,
        executor=executor,
        cwd=cwd,
        requires=(ownership,),
        # The project is named after the run and its ports are leased.
        endpoints=None,
    )
    compose = journaled_compose_resource(
        compose,
        project=project,
        cwd=cwd,
        cleanup_state=cleanup_state,
        command=cleanup_command,
    )
    platform = add_platform(
        workflow,
        request,
        executor=executor,
        cwd=cwd,
        control_plane_process=lambda: compose,
        local_endpoint=api_endpoint,
        requires=(ownership,),
    )
    # A kept soak owns a unique platform, so its functions remain available for
    # investigation without changing other workflows' delete-on-keep default.
    functions = tuple(
        journaled_function_resource(
            resource,
            ownership=lambda function=function: capture_function_owner(
                function.name,
                api_endpoint,
                request.control_plane_image,
                project.name,
                str(cwd.absolute()),
            ),
            cleanup_state=cleanup_state,
            verify_owner=verify_function_owner,
        )
        for function, resource in zip(
            request.functions, platform.functions, strict=True
        )
    )
    ready = resource_of(
        "Wait until every role answers",
        lambda inputs: wait_for_roles(role_endpoints),
        lambda inputs, value: None,
        requires=(*platform.resources, *functions),
    )
    observer = resource_of(
        "Own continuous soak observer",
        lambda inputs: cast(_MeasurementControl, measurement).observer,
        lambda inputs, value: cast(_MeasurementControl, measurement).stop_observer(),
        requires=(*platform.resources, *functions, ready),
        always_release=True,
    )
    workflow.add(
        measurement,
        requires=(ownership, *platform.resources, *functions, observer),
    )
    return workflow
