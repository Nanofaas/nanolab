"""Deploy and check images from a published NanoFaaS distribution."""

from __future__ import annotations

import json
import tomllib
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, override

from sonata_engine import Resource, Task, TaskInputs, TaskOutcome
from sonata_tasks.command import CommandTask
from sonata_tasks.compensation import compensated_resource
from sonata_tasks.docker import DockerInspectTask, DockerTask
from sonata_tasks.execution.models import CommandOptions, TaskResult
from sonata_tasks.execution.ports import CommandTaskExecutor
from sonata_tasks.http import Endpoint, endpoint_argv

from nanolab.core.execution import ExecutionRole
from nanolab.tasks.compose import (
    DestroyDockerCompose,
    DockerComposeProject,
    WaitForDockerCompose,
)
from nanolab.tasks.function import Ownership
from nanolab.tasks.http_function import HttpFunctionRegisterTask, _endpoint_identity
from nanolab.tasks.managed_containers import inspect_managed_container
from nanolab.tasks.recipes.workflow import RecipeDistribution, RecipeImage
from nanolab.tasks.resource_tasks import call, release_call

if TYPE_CHECKING:
    from nanolab.tasks.platform import PlatformFunction


def recipe_watchdog_resource(
    *,
    distribution: Resource[RecipeDistribution],
    executor: CommandTaskExecutor,
    source: Path,
    run_dir: Path,
    container: str,
) -> Resource[str]:
    """Run the published watchdog binary and retain its image/version evidence."""
    owned_id: str | None = None

    def remove(_inputs: TaskInputs, container_id: str | None) -> None:
        if container_id is not None:
            _ = DockerTask(
                "rm",
                "-f",
                container_id,
                executor=executor,
                role="host",
                title="Remove owned watchdog probe",
            ).run(_inputs)

    def acquire(inputs: TaskInputs) -> str:
        nonlocal owned_id
        owned_id = None
        component = inputs.resource(distribution).service("watchdog", "dockerfile")
        manifest = tomllib.loads(
            (source / "runtimes/watchdog/Cargo.toml").read_text(encoding="utf-8")
        )
        expected_version = f"nanofaas-watchdog {manifest['package']['version']}"
        created = (
            DockerTask(
                "create",
                "--name",
                container,
                component.image.reference,
                "--version",
                executor=executor,
                role="host",
                title="Create recipe watchdog probe",
            )
            .run(inputs)
            .value
        )
        owned_id = created.stdout.strip() if created else None
        if not owned_id:
            raise RuntimeError("watchdog create returned no container ID")
        result = (
            DockerTask(
                "start",
                "-a",
                owned_id,
                executor=executor,
                role="host",
                title="Run recipe watchdog version probe",
            )
            .run(inputs)
            .value
        )
        inspection = (
            DockerInspectTask(
                container=owned_id,
                fmt="{{json .}}",
                executor=executor,
                role="host",
                title="Inspect recipe watchdog artifact",
            )
            .run(inputs)
            .value
        )
        actual = json.loads(inspection.stdout) if inspection else {}
        version = result.stdout.strip() if result else ""
        evidence = {
            "container": owned_id,
            "reference": component.image.reference,
            "imageId": actual.get("Image"),
            "exitCode": actual.get("State", {}).get("ExitCode"),
            "version": version,
            "expectedVersion": expected_version,
        }
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "image-service-watchdog.json").write_text(
            json.dumps(evidence) + "\n", encoding="utf-8"
        )
        if evidence["imageId"] != component.image.id:
            raise RuntimeError("watchdog image differs from the recipe distribution")
        if evidence["exitCode"] != 0:
            raise RuntimeError("watchdog process exited with failure")
        if version != expected_version:
            raise RuntimeError("watchdog version differs from the selected source")
        return owned_id

    title = "Verify recipe watchdog artifact"
    return compensated_resource(
        title=title,
        acquire=call(title, acquire),
        compensate=call(f"Compensate {title}", lambda inputs: remove(inputs, owned_id)),
        release=release_call(title, remove),
        requires=(distribution,),
    )


class RecipeFunctionRegisterTask(Task[TaskResult]):
    """Register a function using the image recorded in the distribution."""

    def __init__(
        self,
        function: PlatformFunction,
        *,
        recipe_name: str,
        sdk: str,
        distribution: Resource[RecipeDistribution],
        endpoint: Endpoint,
        executor: CommandTaskExecutor,
        role: ExecutionRole,
        cwd: Path | None = None,
        kind: Literal["function", "service"] = "function",
    ) -> None:
        """Bind the selected recipe component to a NanoFaaS registration."""
        self.title = f"Register {function.name} from recipe"
        self.function = function
        self.recipe_name = recipe_name
        self.sdk = sdk
        self.distribution = distribution
        self.endpoint = endpoint
        self.executor = executor
        self.role: ExecutionRole = role
        self.cwd = cwd
        self.kind = kind

    @override
    def run(self, inputs: TaskInputs) -> TaskOutcome[TaskResult]:
        return self._task(inputs).run(inputs)

    def register(self, inputs: TaskInputs) -> Ownership:
        """Register the recorded image, recording whose function it is."""
        return self._task(inputs).register(inputs)

    def _task(self, inputs: TaskInputs) -> HttpFunctionRegisterTask:
        distribution = inputs.resource(self.distribution)
        component = (
            distribution.service(self.recipe_name, self.sdk)
            if self.kind == "service"
            else distribution.function(self.recipe_name, self.sdk)
        )
        image = component.image.reference
        manifest = replace(self.function.manifest(), image=image)
        return HttpFunctionRegisterTask(
            manifest,
            endpoint=self.endpoint,
            executor=self.executor,
            role=self.role,
            cwd=self.cwd,
        )

    @override
    def _fingerprint_payload(self) -> object:
        return {
            "recipeName": self.recipe_name,
            "sdk": self.sdk,
            "kind": self.kind,
            "function": self.function.name,
            "distribution": self.distribution.title,
        }


def recipe_compose_resource(
    project: DockerComposeProject,
    *,
    distribution: Resource[RecipeDistribution],
    executor: CommandTaskExecutor,
    cwd: Path,
    requires: tuple[Resource[Any], ...] = (),
    endpoints: Resource[None],
) -> Resource[DockerComposeProject]:
    """Start Compose with the reported image, explicitly disabling builds.

    Like `isolated_compose_resource`, it holds `endpoints` before its pre-clean.
    """

    def options(inputs: TaskInputs) -> CommandOptions:
        image = inputs.resource(distribution).control_plane().image.reference
        return CommandOptions(
            cwd=cwd,
            env={**project.env, "NANOFAAS_CONTROL_PLANE_IMAGE": image},
        )

    def down(inputs: TaskInputs) -> None:
        _ = DestroyDockerCompose(
            project,
            executor=executor,
            role=project.role,
            options=options(inputs),
            remove_volumes=True,
            remove_orphans=True,
        ).run(inputs)

    def acquire(inputs: TaskInputs) -> DockerComposeProject:
        down(inputs)
        _ = CommandTask(
            title=f"Deploy Docker Compose project {project.name} from recipe",
            argv=(
                "docker",
                "compose",
                "-f",
                str(project.file),
                "-p",
                project.name,
                "up",
                "-d",
                "--no-build",
                "--wait",
            ),
            executor=executor,
            role=project.role,
            options=options(inputs),
        ).run(inputs)
        _ = WaitForDockerCompose(
            project, executor=executor, role=project.role, options=options(inputs)
        ).run(inputs)
        return project

    title = f"Acquire Docker Compose project {project.name} from recipe"
    return compensated_resource(
        title=title,
        acquire=call(title, acquire),
        compensate=call(f"Compensate {title}", down),
        requires=(endpoints, *requires, distribution),
    )


def verify_server_metadata(
    data: object, expected: RecipeDistribution[RecipeImage | None]
) -> None:
    """Compare the running server's identity with the verified distribution."""
    component = expected.control_plane()
    variant, optimization = component.variant, component.optimization
    if component.sdk == "rust":
        if (component.rust or {}).get("profile") != "release":
            raise RuntimeError("Unsupported Rust validation profile")
        # Cargo's profile describes the binary, independently of its provider.
        variant, optimization = "release", "3"
    if not isinstance(data, dict):
        raise RuntimeError("Invalid build metadata response")
    modules, build = data.get("modules"), data.get("build")
    if (
        not isinstance(modules, list)
        or not all(isinstance(module, str) for module in modules)
        or sorted(modules) != sorted(expected.modules)
        or not isinstance(build, dict)
        or build.get("type") != component.mode
        or build.get("variant") != variant
        or build.get("optimization") != optimization
    ):
        raise RuntimeError("Running control-plane build metadata differs from recipe")
    # Monorepo reports only carry the top-level checkout identity.
    source = component.source if component.source is not None else expected.source
    for key in ("revision", "dirty"):
        value = (source or {}).get(key)
        if value is not None and (
            data.get(key) != value or type(data.get(key)) is not type(value)
        ):
            raise RuntimeError(f"Running control-plane {key} differs from recipe")


class RecipeMetadataCheckTask(Task[None]):
    """Verify build metadata from the running control plane."""

    def __init__(
        self,
        distribution: Resource[RecipeDistribution],
        *,
        executor: CommandTaskExecutor,
        run_dir: Path,
        endpoint: Endpoint,
        role: ExecutionRole = "host",
    ) -> None:
        """Store the distribution and endpoint for the runtime probe."""
        self.title = "Verify recipe build metadata"
        self.distribution = distribution
        self.executor = executor
        self.run_dir = run_dir
        self.endpoint = endpoint
        self.role = role

    @override
    def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
        expected = inputs.resource(self.distribution)
        response = (
            CommandTask(
                title=self.title,
                argv=endpoint_argv(
                    self.endpoint,
                    lambda url: ("curl", "-fsS", f"{url}/modules/build-metadata"),
                ),
                executor=self.executor,
                role=self.role,
                semantic_key=f"recipe-metadata:{self.distribution.title}",
            )
            .run(inputs)
            .value
        )
        if response is None:
            raise RuntimeError("build metadata returned no response")
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "build-metadata.json").write_text(response.stdout)
        try:
            data = json.loads(response.stdout)
        except json.JSONDecodeError as error:
            raise RuntimeError("Invalid build metadata response") from error
        verify_server_metadata(data, expected)
        return TaskOutcome()

    @override
    def _fingerprint_payload(self) -> object:
        # Preserve existing literal-endpoint journals; deferred endpoints use
        # the same stable resource identity as the HTTP task adapters.
        endpoint = (
            self.endpoint
            if isinstance(self.endpoint, str)
            else _endpoint_identity(self.endpoint)
        )
        return {"distribution": self.distribution.title, "endpoint": endpoint}


class RecipeImageCheckTask(Task[None]):
    """Compare a running container's image ID with the distribution report."""

    def __init__(
        self,
        distribution: Resource[RecipeDistribution],
        *,
        executor: CommandTaskExecutor,
        run_dir: Path,
        project: DockerComposeProject,
        cwd: Path,
        function: tuple[str, str, str] | None = None,
        kind: Literal["function", "service"] = "function",
    ) -> None:
        """Store the distribution and container to inspect."""
        self.title = (
            "Verify recipe control-plane image"
            if function is None
            else f"Verify recipe image of {function[0]}"
        )
        self.distribution = distribution
        self.executor = executor
        self.run_dir = run_dir
        self.project = project
        self.cwd = cwd
        self.function = function
        self.kind = kind

    @override
    def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
        expected = inputs.resource(self.distribution)
        if self.function is None:
            component = expected.control_plane()
            result = (
                CommandTask(
                    title="Locate recipe control plane",
                    argv=(
                        "docker",
                        "compose",
                        "-f",
                        str(self.project.file),
                        "-p",
                        self.project.name,
                        "ps",
                        "-q",
                        "control-plane",
                    ),
                    executor=self.executor,
                    role="host",
                    options=CommandOptions(cwd=self.cwd),
                )
                .run(inputs)
                .value
            )
            self.run_dir.mkdir(parents=True, exist_ok=True)
            (self.run_dir / "compose-ps-control-plane.json").write_text(
                json.dumps({"stdout": result.stdout if result else None}) + "\n"
            )
            container = result.stdout.strip() if result else ""
            if not container:
                raise RuntimeError("Recipe container was not found")
            result = (
                CommandTask(
                    title=f"Inspect image of {container}",
                    argv=("docker", "inspect", "--format", "{{.Image}}", container),
                    executor=self.executor,
                    role="host",
                )
                .run(inputs)
                .value
            )
            actual = result.stdout.strip() if result else ""
        else:
            registration_name, recipe_name, sdk = self.function
            component = (
                expected.service(recipe_name, sdk)
                if self.kind == "service"
                else expected.function(recipe_name, sdk)
            )
            observed = inspect_managed_container(
                function=registration_name,
                replica=1,
                executor=self.executor,
                role="host",
                inputs=inputs,
                cwd=self.cwd,
            )
            container = observed["Id"]
            actual = observed.get("Image")
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / f"image-{component.kind}-{component.name}.json").write_text(
            json.dumps(
                {
                    "container": container,
                    "imageId": actual,
                    "reference": component.image.reference,
                }
            )
            + "\n"
        )
        if actual != component.image.id:
            raise RuntimeError(
                f"Running image of {container} is {actual!r}, "
                f"distribution says {component.image.id!r}"
            )
        return TaskOutcome()

    @override
    def _fingerprint_payload(self) -> object:
        return {
            "distribution": self.distribution.title,
            "function": self.function,
            "kind": self.kind,
        }
