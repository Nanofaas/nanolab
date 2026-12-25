"""Assemble the two-instance offload scenario into an executable workflow."""

import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sonata_engine import Resource, Workflow
from sonata_tasks.execution.bindings import RoleBindings, RoleBoundCommandTaskExecutor

from nanolab.application.functions import resolve_function
from nanolab.config.scenario import ScenarioConfig
from nanolab.core.control_plane import control_plane_jar
from nanolab.core.deployment import (
    LOCAL_CONTROL_PLANE_API_PORT,
    LOCAL_CONTROL_PLANE_MANAGEMENT_PORT,
)
from nanolab.tasks.compose import local_registry
from nanolab.tasks.control_plane_process import control_plane_process
from nanolab.tasks.offload import (
    OffloadWorkflowRequest,
    build_offload_workflow,
)
from nanolab.tasks.platform import PlatformFunction

# Two control planes on one machine, so the ports are split rather than
# discovered. The edge reuses validate's pair because a container-backed
# nanoFaaS always answers there; the cloud takes the next block.
EDGE_ENDPOINT = f"http://127.0.0.1:{LOCAL_CONTROL_PLANE_API_PORT}"
EDGE_MANAGEMENT = f"http://127.0.0.1:{LOCAL_CONTROL_PLANE_MANAGEMENT_PORT}"
CLOUD_ENDPOINT = "http://127.0.0.1:19090"
CLOUD_MANAGEMENT = "http://127.0.0.1:19091"


def _health_probe(management_url: str) -> Callable[[], bool]:
    """Readiness on the management port: the actuator never lives on the API one."""
    health_url = f"{management_url}/actuator/health"

    def ready() -> bool:
        try:
            # `management_url` reaches here only from this module's
            # EDGE_MANAGEMENT/CLOUD_MANAGEMENT constants, both literal
            # 127.0.0.1 http URLs, so no scheme is caller-chosen.
            with urllib.request.urlopen(health_url, timeout=1) as response:  # nosec B310
                return response.status == 200
        except OSError:
            return False

    return ready


# Each server manages its own replica of the function on the same daemon.
_MANAGED_ARGV = (
    "--nanofaas.deployment.default-backend=container-local",
    "--nanofaas.container-local.runtime-adapter=docker",
    "--nanofaas.container-local.bind-host=127.0.0.1",
)


def _cloud_argv(jar: Path) -> tuple[str, ...]:
    """Return the argv for the cloud instance, which runs the function itself."""
    return (
        "java",
        "-jar",
        str(jar),
        "--server.port=19090",
        "--management.server.port=19091",
        "--sync-queue.enabled=false",
        *_MANAGED_ARGV,
    )


def _edge_argv(jar: Path) -> tuple[str, ...]:
    """Return the argv for the edge instance, which proxies to the cloud."""
    return (
        "java",
        "-jar",
        str(jar),
        f"--server.port={LOCAL_CONTROL_PLANE_API_PORT}",
        f"--management.server.port={LOCAL_CONTROL_PLANE_MANAGEMENT_PORT}",
        "--sync-queue.enabled=false",
        *_MANAGED_ARGV,
        "--nanofaas.container-local.namespace=edge",
        f"--nanofaas.offload.target-url={CLOUD_ENDPOINT}",
    )


def _plane(
    title: str, argv: tuple[str, ...], management_url: str, repo_root: Path
) -> Callable[[], Resource[Any]]:
    def factory() -> Resource[Any]:
        return control_plane_process(
            title=title,
            argv=argv,
            cwd=repo_root,
            ready=_health_probe(management_url),
        )

    return factory


def build_offload_plan(
    config: ScenarioConfig,
    bindings: RoleBindings,
    *,
    repo_root: Path | None = None,
    build_root: Path | None = None,
) -> Workflow:
    """Compile the offload scenario into a Sonata workflow.

    `build_root` is where the host's builds land when they run in a staged
    copy of the checkout; both control planes run the jar built there.

    The legacy builder rendered every task as a spec, then took the result apart
    to inject the two control planes: it filtered the start ids out, built the
    rest, and inserted resources back at the indices the removed specs had
    occupied. They are resources the workflow is handed now, and the teardown —
    two registrations and two processes — is the release half of what it holds.
    """
    if config.workflow != "offload":
        raise ValueError("offload plan requires an offload scenario")
    root = repo_root or Path.cwd()
    request = OffloadWorkflowRequest(
        functions=tuple(
            PlatformFunction(
                name=resolved.name,
                image=resolved.image,
                payload=resolved.payload,
                build_argv=resolved.build_argv,
                image_build_argv=resolved.image_build_argv,
                timeout_ms=resolved.timeout_ms,
                concurrency=resolved.concurrency,
                queue_size=resolved.queue_size,
                max_retries=resolved.max_retries,
            )
            for key in config.functions
            for resolved in (resolve_function(config, key, source_root=repo_root),)
        ),
        cloud_endpoint=CLOUD_ENDPOINT,
        edge_endpoint=EDGE_ENDPOINT,
        edge_management=EDGE_MANAGEMENT,
    )
    _, registry = local_registry(RoleBoundCommandTaskExecutor(bindings))
    built = build_root or root
    jar = control_plane_jar(root, build_root=built)
    return build_offload_workflow(
        request,
        bindings,
        cwd=root,
        cloud=_plane(
            "Acquire cloud control plane", _cloud_argv(jar), CLOUD_MANAGEMENT, built
        ),
        edge=_plane(
            "Acquire edge control plane", _edge_argv(jar), EDGE_MANAGEMENT, built
        ),
        push_function_images=True,
        requires=(registry,),
    )
