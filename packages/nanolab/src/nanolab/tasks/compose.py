"""Docker Compose resources that run an experiment in a fresh, isolated project."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sonata_engine import Resource, TaskInputs
from sonata_tasks.compose import (
    DeployDockerCompose,
    DestroyDockerCompose,
    WaitForDockerCompose,
)
from sonata_tasks.compose import (
    DockerComposeProject as SharedDockerComposeProject,
)
from sonata_tasks.compose import (
    docker_compose_resource as shared_compose_resource,
)
from sonata_tasks.execution.models import CommandOptions
from sonata_tasks.execution.ports import CommandTaskExecutor
from sonata_tasks.registry import docker_registry_resource

from nanolab.core.deployment import REGISTRY_CONTAINER_NAME
from nanolab.core.locks import lock_path, try_lock, unlock
from nanolab.tasks.resource_tasks import resource_of
from nanolab.workspace.paths import bundled_assets_root, platform_root


@dataclass(frozen=True, slots=True)
class DockerComposeProject(SharedDockerComposeProject):
    """A shared Compose project pinned to a role and carrying its own env."""

    role: str = "host"
    env: Mapping[str, str] = field(default_factory=dict)


def platform_compose_project(
    name: str, root: Path, *, env: Mapping[str, str], image: str | None = None
) -> DockerComposeProject:
    """Return the platform's stack around the control plane of a Java checkout.

    The platform only runs published images, so without one to use as it is the
    bundled file adds the build of the checkout to what the platform declares.

    A platform checkout has no control plane to build. With one as `root` the
    operator names the image or the Java checkout; ValueError if neither.
    """
    root = root.resolve()
    platform = (platform_root(root) or root) / "deploy/compose/compose.yaml"
    if image is None and (root / "bom.yaml").is_file():
        image = os.getenv("NANOFAAS_CONTROL_PLANE_IMAGE", "").strip() or None
        if image is None:
            java = os.getenv("NANOFAAS_JAVA_ROOT", "").strip()
            if not java:
                raise ValueError(
                    "NANOFAAS_ROOT is the platform checkout: set NANOFAAS_JAVA_ROOT "
                    "to the Java checkout to build, or NANOFAAS_CONTROL_PLANE_IMAGE "
                    "to an image to run"
                )
            root = Path(java).expanduser().resolve()
    if image is None:
        file = bundled_assets_root() / "compose/control-plane-from-source.yaml"
        source = {
            "NANOFAAS_JAVA_ROOT": str(root),
            "NANOFAAS_PLATFORM_COMPOSE": str(platform),
        }
    else:
        file, source = platform, {"NANOFAAS_CONTROL_PLANE_IMAGE": image}
    return DockerComposeProject(
        name=name,
        file=file,
        ready_url="http://127.0.0.1:8081/actuator/health/readiness",
        env={**env, **source},
        build=image is None,
    )


class ComposeEndpointsBusyError(RuntimeError):
    """Another NanoLab run holds this target's Compose endpoints."""


def compose_endpoints_lock(
    *, executor: CommandTaskExecutor, role: str
) -> Resource[None]:
    """Hold the target's Compose endpoints for the whole run, or fail at once.

    NanoFaaS's compose file publishes fixed ports (8080, 8081, 9090) and the
    projects have fixed names, so two runs on one Docker daemon cannot coexist:
    the second one's pre-clean took the first one's project down, volumes
    included. The lock is keyed on where `role`'s commands run, and everything
    a run does to that daemon's shared state must require it.

    The flock dies with the process, but a kept run's project does not, nor
    an interrupted one's. So the holder is also recorded in the file and
    cleared on release: a record found on acquire means a run never released
    what it held, and the next run refuses rather than pre-clean it.
    """
    target = executor.binding_key(role)
    path = lock_path(
        "nanolab-compose-locks", hashlib.sha256(target.encode()).hexdigest()[:16]
    )
    held: list[int] = []

    def acquire(_inputs: TaskInputs) -> None:
        descriptor = try_lock(path)
        if descriptor is None:
            raise ComposeEndpointsBusyError(
                f"another NanoLab run is using the Compose endpoints on {target}"
            )
        previous = os.read(descriptor, 4096).decode(errors="replace").strip()
        if previous:
            unlock(descriptor)
            raise ComposeEndpointsBusyError(
                f"the Compose endpoints on {target} were left by a run that was "
                f"kept or interrupted ({previous}): remove its function containers "
                "(label io.nanofaas.managed=true), Compose project and local "
                f"registry, then delete {path}"
            )
        _ = os.write(descriptor, f"pid {os.getpid()}\n".encode())
        held.append(descriptor)

    def release(_inputs: TaskInputs, _value: None) -> None:
        while held:
            descriptor = held.pop()
            os.ftruncate(descriptor, 0)
            unlock(descriptor)

    return resource_of(
        f"Acquire Compose endpoints on {target}",
        acquire,
        release,
        always_release=True,
        idempotent=True,
    )


def local_registry(
    executor: CommandTaskExecutor, *, requires: tuple[Resource[Any], ...] = ()
) -> tuple[Resource[None], Resource[Any]]:
    """Return the endpoints lock and the host's registry, which requires it.

    The registry has a fixed name and a second run adopts it as it finds it, so
    without the lock the first run removes it while the second still pushes.
    """
    endpoints = compose_endpoints_lock(executor=executor, role="host")
    return endpoints, docker_registry_resource(
        executor=executor,
        role="host",
        container=REGISTRY_CONTAINER_NAME,
        requires=(endpoints, *requires),
    )


def isolated_compose_resource(
    project: DockerComposeProject,
    *,
    executor: CommandTaskExecutor,
    cwd: Path | None = None,
    requires: tuple[Resource[Any], ...] = (),
    endpoints: Resource[None] | None,
) -> Resource[DockerComposeProject]:
    """Run the experiment in a fresh Compose project and remove all state.

    The project holds `endpoints` before its pre-clean, so a fixed-name,
    fixed-port project never takes down another run's. Only a project whose
    name and ports are its run's own passes None.
    """
    return shared_compose_resource(
        project,
        executor=executor,
        role=project.role,
        options=CommandOptions(cwd=cwd, env=project.env),
        pre_clean=True,
        remove_volumes=True,
        remove_orphans=True,
        requires=requires if endpoints is None else (endpoints, *requires),
    )


docker_compose_resource = isolated_compose_resource

__all__ = [
    "ComposeEndpointsBusyError",
    "DeployDockerCompose",
    "DestroyDockerCompose",
    "DockerComposeProject",
    "WaitForDockerCompose",
    "compose_endpoints_lock",
    "docker_compose_resource",
    "isolated_compose_resource",
    "local_registry",
]
