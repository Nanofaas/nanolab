"""Build, deploy and register the platform that `validate` and `loadtest` share."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, cast, override
from uuid import uuid4

from sonata_engine import (
    Evidence,
    Resource,
    ReusableTask,
    Steps,
    Task,
    TaskInputs,
    TaskOutcome,
    Workflow,
)
from sonata_tasks.command import CommandTask
from sonata_tasks.compensation import compensated_resource
from sonata_tasks.docker import DockerBuildTask, DockerPushTask
from sonata_tasks.execution.bindings import (
    CommandTaskExecutor,
)
from sonata_tasks.execution.models import CommandOptions, TaskResult
from sonata_tasks.gradle import GradleTask
from sonata_tasks.helm import HelmInstallTask, HelmReleaseSpec, HelmUninstallTask

from nanolab.core.control_plane import control_plane_project
from nanolab.core.deployment import (
    DEFAULT_NAMESPACE,
    LOCAL_CONTROL_PLANE_API_PORT,
    LOCAL_REGISTRY,
)
from nanolab.core.execution import ExecutionRole
from nanolab.functions.catalog import remote_catalog_command
from nanolab.tasks.components.helm import recipe_helm_overrides
from nanolab.tasks.function import Ownership, function_resource
from nanolab.tasks.http_function import (
    Endpoint,
    HttpFunctionDeleteTask,
    HttpFunctionRegisterTask,
)
from nanolab.tasks.kubectl import (
    ClusterIpEndpointTask,
    KubectlTask,
    k8s_deployment_readiness,
)
from nanolab.tasks.manifest import FunctionManifest
from nanolab.tasks.recipes.kubernetes import (
    MinikubeTarget,
    RecipeKubernetesImageCheckTask,
    kubernetes_api_endpoint_resource,
)
from nanolab.tasks.recipes.validation import (
    RecipeFunctionRegisterTask,
    RecipeImageCheckTask,
    RecipeMetadataCheckTask,
)
from nanolab.tasks.recipes.workflow import RecipeBinding
from nanolab.tasks.resource_tasks import call

Backend = Literal["container", "containerd", "k8s"]
Build = Literal["docker", "buildpack"]

CONTROL_PLANE_SERVICE = "control-plane"
CONTROL_PLANE_PORT = 8080

_MODULES: dict[Backend, str] = {
    "container": "container-deployment-provider",
    "containerd": "containerd-deployment-provider",
    "k8s": "k8s-deployment-provider",
}


@dataclass(frozen=True, slots=True)
class PlatformFunction:
    """One function the platform is asked to deploy.

    No `key`: the legacy request carried one only to build task ids by hand
    (`images.build.{key}`). Sonata derives identity from the title, so the name
    is enough.
    """

    name: str
    image: str
    payload: str
    build_argv: tuple[str, ...]
    image_build_argv: tuple[str, ...] | None = None
    resources: dict[str, Any] | None = None
    scaling_config: dict[str, Any] | None = None
    offload: dict[str, Any] | None = None
    timeout_ms: int = 5000
    concurrency: int = 2
    queue_size: int = 20
    max_retries: int = 3
    env: dict[str, str] | None = None
    runtime_mode: str | None = None
    execution_mode: str = "DEPLOYMENT"
    prebuilt: bool = False

    def manifest(self) -> FunctionManifest:
        """Build the manifest this function is registered with."""
        return FunctionManifest(
            name=self.name,
            image=self.image,
            execution_mode=self.execution_mode,
            timeout_ms=self.timeout_ms,
            concurrency=self.concurrency,
            queue_size=self.queue_size,
            max_retries=self.max_retries,
            resources=self.resources,
            scaling_config=self.scaling_config,
            offload=self.offload,
            env=self.env,
            runtime_mode=self.runtime_mode,
        )


@dataclass(frozen=True, slots=True)
class PlatformRequest:
    """Everything the shared platform half needs that is not an executor."""

    backend: Backend
    functions: tuple[PlatformFunction, ...]
    build: Build = "docker"
    namespace: str = DEFAULT_NAMESPACE
    registry: str = LOCAL_REGISTRY
    additional_modules: tuple[str, ...] = ()
    build_images: bool = True
    recipe: RecipeBinding | None = None
    build_control_plane: bool = True
    push_function_images: bool = False
    containerd_maven_repository: Path | None = None
    control_plane_image: str | None = None
    # What the source being built looks like. Callers that can fingerprint their
    # checkout pass it here and the built image is named after it, so a rebuilt
    # control plane arrives under a name the cluster has never seen and Helm
    # rolls the pod. A fixed tag leaves the manifest identical, and the old pod
    # keeps running while every task reports success.
    source_fingerprint: str | None = None
    helm_release: str = "nanofaas"
    helm_chart: str = "deploy/helm/nanofaas"
    helm_values: tuple[str, ...] = ()
    # Overrides the role the backend implies. `offload-loadtest` puts two
    # platforms on two clusters at once, so one of them cannot be "stack".
    execution_role: ExecutionRole | None = None
    # Names the side in every title this platform contributes. Empty for the
    # workflows with one platform; without it a plan holding two shows
    # "Check kubectl is usable" twice and a reader cannot tell which cluster.
    label: str = ""
    # Where the functions' ownership markers live, for a run that resumes.
    function_ledger: Path | None = None

    def titled(self, title: str) -> str:
        """Prefix `title` with the side label, when there is one."""
        return f"{title} on the {self.label}" if self.label else title

    def __post_init__(self) -> None:
        """Give recipes build ownership and validate the platform inputs."""
        if not self.functions:
            raise ValueError("a platform request needs at least one function")
        if self.recipe is not None:
            for flag in ("build_images", "build_control_plane", "push_function_images"):
                object.__setattr__(self, flag, False)
        if (
            self.backend == "k8s"
            and not self.build_images
            and self.control_plane_image is None
            and self.recipe is None
        ):
            raise ValueError(
                "control_plane_image is required when build_images is false"
            )

    @property
    def role(self) -> ExecutionRole:
        """Kubernetes work runs on the cluster's VM; container work runs here."""
        if self.execution_role is not None:
            return self.execution_role
        return "host" if self.backend == "container" else "stack"

    def control_plane_modules(self) -> tuple[str, ...]:
        """Return the backend's module plus every additional one requested."""
        return (_MODULES[self.backend], *self.additional_modules)

    def control_plane_image_tag(self) -> str:
        """Return the image tag the built control plane is published under.

        The modules go into the hash because they are a build input: the same
        checkout compiled with and without the autoscaler yields two different
        binaries, and two scenarios that differ only there would otherwise push
        both under one name — the second one silently never reaching the cluster.
        """
        if self.source_fingerprint is None:
            return "e2e"
        digest = hashlib.sha256(
            "\0".join((self.source_fingerprint, *self.control_plane_modules())).encode(
                "utf-8"
            )
        ).hexdigest()
        return f"e2e-{digest[:12]}"

    def control_plane_image_reference(self) -> str:
        """Return the reference the control plane is built and pushed as."""
        return self.control_plane_image or (
            f"{self.registry}/nanofaas/control-plane:{self.control_plane_image_tag()}"
        )


def _control_plane_build(
    request: PlatformRequest,
    executor: CommandTaskExecutor,
    cwd: Path | None,
) -> CommandTask:
    target = ":control-plane:bootJar"
    modules = request.control_plane_modules()
    if request.backend == "containerd":
        if request.containerd_maven_repository is None:
            raise ValueError(
                "containerd Maven repository is required for control-plane build"
            )
        return CommandTask(
            title=request.titled("Build control plane"),
            argv=(
                "./gradlew",
                target,
                f"-PcontrolPlaneModules={','.join(modules)}",
                "-PcontainerdMavenLocal=true",
                f"-Dmaven.repo.local={request.containerd_maven_repository}",
                "--no-daemon",
            ),
            executor=executor,
            role=request.role,
            options=CommandOptions(cwd=cwd),
        )
    return GradleTask(
        target,
        title=request.titled("Build control plane"),
        executor=executor,
        role=request.role,
        properties={"controlPlaneModules": ",".join(modules)},
        options=CommandOptions(cwd=cwd),
    )


def _helm_release_with_endpoint(
    request: PlatformRequest,
    executor: CommandTaskExecutor,
    cwd: Path | None,
    requires: tuple[Resource[Any], ...],
) -> Resource[str]:
    """Acquire the control plane's Helm release, whose value is where it answers.

    A `Steps` composite rather than `helm_release_resource`, because this
    release's value is not its spec: the address exists only once the Service
    does. Three steps, each doing one thing and handing on what it produced —
    install, read the ClusterIP, say where that is.

    Still one compiled unit, so ordinals and `Selection` are unaffected; the
    steps show up in the event stream, where a run that used to sit silent
    through a chart install now says which half it is in.

    Resolving inside the acquire is what makes a chart that installs but never
    exposes a ClusterIP fail the acquire — and therefore uninstall — instead of
    leaving a release behind for a later task to trip over.

    Recipe releases derive their runtime, modules and image on the node
    that holds the verified distribution. Cleanup never reruns conversion.
    """
    distribution = request.recipe.distribution if request.recipe else None

    spec = HelmReleaseSpec(
        release=request.helm_release,
        chart=request.helm_chart,
        namespace=request.namespace,
        values=request.helm_values,
    )
    options = CommandOptions(cwd=cwd)
    attempted = False

    def install_spec(inputs: TaskInputs) -> HelmReleaseSpec:
        if distribution is None:
            return spec
        selected = inputs.resource(distribution)
        component = selected.control_plane()
        overrides = recipe_helm_overrides(spec.values, mode=component.mode)
        if selected.helm_inputs is None:
            if component.sdk != "java":
                raise ValueError("Rust recipes require platform scripts/helm_values.py")
            repository, tag = component.image.reference.rsplit(":", 1)
            values = (
                "--set-string",
                f"controlPlane.image.repository={repository}",
                "--set-string",
                f"controlPlane.image.tag={tag}",
            )
        else:
            script, report = selected.helm_inputs
            if not selected.report_sha256:
                raise ValueError("Missing recipe distribution checksum")
            output = report.parent.parent / f"helm-values-{uuid4().hex}.json"
            _ = CommandTask(
                title="Generate Helm values from the verified recipe",
                argv=(
                    "python3",
                    "-I",
                    str(script),
                    str(report),
                    "--report-sha256",
                    selected.report_sha256,
                    "--output",
                    str(output),
                ),
                executor=executor,
                role=request.role,
                options=options,
            ).run(inputs)
            values = ("-f", str(output))
        return replace(spec, values=(*values, *overrides))

    def uninstall(inputs: TaskInputs) -> None:
        if attempted:
            _ = HelmUninstallTask(
                spec, executor=executor, role=request.role, options=options
            ).run(inputs)

    def acquire(inputs: TaskInputs) -> str:
        nonlocal attempted
        attempted = False
        install = install_spec(inputs)
        attempted = True
        steps = Steps(
            title=title,
            steps=(
                HelmInstallTask(
                    install, executor=executor, role=request.role, options=options
                ),
                KubectlTask(
                    "get",
                    "service",
                    CONTROL_PLANE_SERVICE,
                    "-o=jsonpath={.spec.clusterIP}",
                    executor=executor,
                    role=request.role,
                    namespace=request.namespace,
                    title=f"Read the {CONTROL_PLANE_SERVICE} address",
                    options=options,
                ),
                ClusterIpEndpointTask(
                    service=CONTROL_PLANE_SERVICE, port=CONTROL_PLANE_PORT
                ),
            ),
        )
        return cast(str, steps.run(inputs).value)

    suffix = " from recipe" if distribution is not None else ""
    title = request.titled(f"Acquire Helm release {request.helm_release}{suffix}")
    return compensated_resource(
        title=title,
        acquire=call(title, acquire),
        compensate=call(f"Compensate {title}", uninstall),
        requires=requires if distribution is None else (*requires, distribution),
    )


@dataclass(frozen=True, slots=True)
class Platform:
    """What the platform half left behind for a workflow to use.

    `endpoint` is where the control plane answers — a plain string locally, the
    Helm release resource on Kubernetes, where the address exists only once the
    Service does. `functions` are the registered functions, one resource each,
    so a consumer declares the ones it needs and the compiler places their
    release after the last of them.
    """

    endpoint: Endpoint
    resources: tuple[Resource[Any], ...]
    functions: tuple[Resource[Ownership], ...]


def _check_kubectl(
    workflow: Workflow,
    request: PlatformRequest,
    executor: CommandTaskExecutor,
    cwd: Path | None,
    requires: tuple[Resource[Any], ...],
) -> None:
    if request.backend == "k8s":
        workflow.add(
            KubectlTask(
                "version",
                "--client",
                executor=executor,
                role=request.role,
                title=request.titled("Check kubectl is usable"),
                options=CommandOptions(cwd=cwd),
            ),
            requires=requires,
        )


def _add_function_build(
    workflow: Workflow,
    request: PlatformRequest,
    function: PlatformFunction,
    executor: CommandTaskExecutor,
    cwd: Path | None,
    requires: tuple[Resource[Any], ...],
) -> None:
    def build_command(argv: tuple[str, ...]) -> tuple[str, ...]:
        return argv if request.role == "host" else remote_catalog_command(argv)

    if function.image_build_argv is not None:
        workflow.add(
            CommandTask(
                title=request.titled(f"Build application artifact: {function.name}"),
                argv=build_command(function.build_argv),
                executor=executor,
                role=request.role,
                options=CommandOptions(cwd=cwd),
            ),
            requires=requires,
        )
    workflow.add(
        CommandTask(
            title=request.titled(f"Build image {function.name}"),
            argv=build_command(function.image_build_argv or function.build_argv),
            executor=executor,
            role=request.role,
            options=CommandOptions(cwd=cwd),
        ),
        requires=requires,
    )


class VerifiedImageBuild(ReusableTask):
    """Reuse only a source-keyed image still on the same execution role."""

    idempotent = True

    def __init__(self, build: DockerBuildTask, image: str, source: str) -> None:
        """Bind the probe to the build executor and its source fingerprint."""
        self.title = build.title
        self.build = build
        self.image = image
        self.source = source

    @property
    @override
    def reuse_key(self) -> str:
        return f"{self.build.role}:{self.image}:{self.source}"

    def _identity(self) -> str | None:
        probe = CommandTask(
            title="Inspect built image",
            argv=("docker", "image", "inspect", "--format", "{{.Id}}", self.image),
            executor=self.build.executor,
            role=self.build.role,
            options=self.build.options,
        )
        try:
            result = probe.run(TaskInputs.empty()).value
        except (RuntimeError, OSError):
            return None
        identity = result.stdout.strip() if result else ""
        return identity if re.fullmatch(r"sha256:[0-9a-f]{64}", identity) else None

    def verify(self, evidence: Evidence) -> bool:
        """Never pass a reference read from a journal to Docker."""
        return (
            evidence.reference == self.image
            and evidence.digest is not None
            and self._identity() == evidence.digest
        )

    @override
    def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
        self.build.run(inputs)
        identity = self._identity()
        if identity is None:
            return TaskOutcome()
        return TaskOutcome(evidence=(Evidence(self.reuse_key, self.image, identity),))


def _add_build_tasks(
    workflow: Workflow,
    request: PlatformRequest,
    executor: CommandTaskExecutor,
    cwd: Path | None,
    requires: tuple[Resource[Any], ...],
) -> None:
    if request.build_images:
        if request.build_control_plane:
            workflow.add(
                _control_plane_build(request, executor, cwd),
                requires=requires,
            )
        if request.backend == "k8s":
            image = request.control_plane_image_reference()
            # Titled by repository, not by the full reference: the tag now
            # carries a source fingerprint, and a task id that changes with
            # every edit would churn the journal and every run's task list.
            repository = (
                image.rsplit(":", 1)[0] if ":" in image.rsplit("/", 1)[-1] else image
            )
            project = control_plane_project(cwd or Path.cwd())
            build = DockerBuildTask(
                image=image,
                dockerfile=str(project / "Dockerfile"),
                context=str(project),
                executor=executor,
                role=request.role,
                title=request.titled(f"Build image {repository}"),
                options=CommandOptions(cwd=cwd),
            )
            if request.source_fingerprint and request.control_plane_image is None:
                workflow.add(
                    VerifiedImageBuild(build, image, request.source_fingerprint),
                    requires=requires,
                )
            else:
                workflow.add(build, requires=requires)
            workflow.add(
                DockerPushTask(
                    image=image,
                    executor=executor,
                    role=request.role,
                    title=request.titled(f"Push image {repository}"),
                    options=CommandOptions(cwd=cwd),
                ),
                requires=requires,
            )
        local_tags: set[str] = set()
        for function in request.functions:
            if function.prebuilt:
                image = function.image
                if (
                    not image.startswith(f"{request.registry}/")
                    or "@" in image
                    or image in local_tags
                ):
                    continue
                local_tags.add(image)
            else:
                _add_function_build(
                    workflow, request, function, executor, cwd, requires
                )
            if request.backend == "k8s" or request.push_function_images:
                workflow.add(
                    DockerPushTask(
                        image=function.image,
                        executor=executor,
                        role=request.role,
                        title=request.titled(f"Push image {function.image}"),
                        options=CommandOptions(cwd=cwd),
                    ),
                    requires=requires,
                )


def resolve_platform_endpoint(
    request: PlatformRequest,
    control_plane_process: Callable[[], Resource[Any]] | None,
    executor: CommandTaskExecutor,
    cwd: Path | None,
    requires: tuple[Resource[Any], ...],
    local_endpoint: str,
) -> tuple[tuple[Resource[Any], ...], Endpoint]:
    """Return the resources a platform needs and the endpoint it serves on."""
    resources: tuple[Resource[Any], ...] = ()
    endpoint: Endpoint = local_endpoint
    if request.backend == "k8s":
        release = _helm_release_with_endpoint(request, executor, cwd, requires)
        if request.recipe is not None and request.recipe.target is not None:
            if request.recipe.kubeconfig is None:
                raise ValueError("a Minikube target needs its captured kubeconfig")
            forwarded = kubernetes_api_endpoint_resource(
                release=release,
                namespace=request.namespace,
                target=cast(Resource[MinikubeTarget], request.recipe.target),
                executor=executor,
                run_dir=request.recipe.run_dir,
                kubeconfig=request.recipe.kubeconfig,
            )
            resources, endpoint = (release, forwarded), forwarded
        else:
            resources, endpoint = (release,), release
    elif control_plane_process is not None:
        resources = (control_plane_process(),)
    return resources, endpoint


class _ReroutedDeleteTask(HttpFunctionDeleteTask):
    """Use the current run-owned API endpoint when a rollout replaced its tunnel."""

    def __init__(
        self,
        name: str,
        *,
        endpoint: Endpoint,
        overrides: dict[str, str],
        executor: CommandTaskExecutor,
        role: ExecutionRole,
        cwd: Path | None,
    ) -> None:
        """Retain the shared delete contract and the run's endpoint updates."""
        super().__init__(name, endpoint=endpoint, executor=executor, role=role, cwd=cwd)
        self._function_name = name
        self._endpoint = endpoint
        self._overrides = overrides
        self._delete_executor = executor
        self._delete_role: ExecutionRole = role
        self._delete_cwd = cwd

    def run(self, inputs: TaskInputs) -> TaskOutcome[TaskResult]:
        """Delegate cleanup to the shared task using the reopened endpoint."""
        url = (
            self._endpoint
            if isinstance(self._endpoint, str)
            else inputs.resource(self._endpoint)
        )
        return HttpFunctionDeleteTask(
            self._function_name,
            endpoint=self._overrides.get(url, url),
            executor=self._delete_executor,
            role=self._delete_role,
            cwd=self._delete_cwd,
        ).run(inputs)


def _function_resource(
    request: PlatformRequest,
    function: PlatformFunction,
    endpoint: Endpoint,
    requires: tuple[Resource[Any], ...],
    resources: tuple[Resource[Any], ...],
    executor: CommandTaskExecutor,
    cwd: Path | None,
    endpoint_overrides: dict[str, str] | None = None,
) -> Resource[Ownership]:
    return function_resource(
        name=request.titled(function.name),
        # Registering only asks the control plane to create the Deployment;
        # it answers before the pod does. A live run invoked 0.4s later and
        # got POOL_ERROR: Connection refused against a Service whose
        # ClusterIP already existed.
        readiness=(
            k8s_deployment_readiness(
                deployment=f"fn-{function.name}",
                namespace=request.namespace,
                executor=executor,
                role=request.role,
                options=CommandOptions(cwd=cwd),
            )
            if request.backend == "k8s"
            else ()
        ),
        register=(
            RecipeFunctionRegisterTask(
                function,
                recipe_name=request.recipe.functions[function.name][0],
                sdk=request.recipe.functions[function.name][1],
                kind="service"
                if function.name in request.recipe.services
                else "function",
                distribution=request.recipe.distribution,
                endpoint=endpoint,
                executor=executor,
                role=request.role,
                cwd=cwd,
            )
            if request.recipe is not None and function.name in request.recipe.functions
            else HttpFunctionRegisterTask(
                function.manifest(),
                endpoint=endpoint,
                executor=executor,
                role=request.role,
                cwd=cwd,
            )
        ),
        delete=_ReroutedDeleteTask(
            function.name,
            endpoint=endpoint,
            overrides=endpoint_overrides,
            executor=executor,
            role=request.role,
            cwd=cwd,
        )
        if endpoint_overrides is not None
        else HttpFunctionDeleteTask(
            function.name,
            endpoint=endpoint,
            executor=executor,
            role=request.role,
            cwd=cwd,
        ),
        requires=(
            *requires,
            *resources,
            *((request.recipe.distribution,) if request.recipe is not None else ()),
        ),
        ledger=request.function_ledger,
    )


def add_platform(
    workflow: Workflow,
    request: PlatformRequest,
    *,
    executor: CommandTaskExecutor,
    cwd: Path | None = None,
    control_plane_process: Callable[[], Resource[Any]] | None = None,
    local_endpoint: str = f"http://127.0.0.1:{LOCAL_CONTROL_PLANE_API_PORT}",
    requires: tuple[Resource[Any], ...] = (),
    endpoint_overrides: dict[str, str] | None = None,
) -> Platform:
    """Add everything up to and including registered functions.

    Shared because `validate` and `loadtest` need exactly the same platform and
    differ only in what they do to it afterwards — one invokes and inspects, the
    other puts it under load. The legacy pair had the same arrangement, with
    `loadtest` importing `k8s_deployment_specs` out of the validate module; this
    is that, given a home of its own so neither workflow imports the other.
    """
    _check_kubectl(workflow, request, executor, cwd, requires)

    _add_build_tasks(workflow, request, executor, cwd, requires)

    resources, endpoint = resolve_platform_endpoint(
        request, control_plane_process, executor, cwd, requires, local_endpoint
    )

    functions = tuple(
        _function_resource(
            request,
            function,
            endpoint,
            requires,
            resources,
            executor,
            cwd,
            endpoint_overrides,
        )
        for function in request.functions
    )

    return Platform(endpoint=endpoint, resources=resources, functions=functions)


def _recipe_target(binding: RecipeBinding) -> tuple[Resource[Any], ...]:
    return (binding.target,) if binding.target is not None else ()


def recipe_image_requires(request: PlatformRequest) -> tuple[Resource[Any], ...]:
    """Return what any image check reads: the report and the captured target."""
    if request.recipe is None:
        raise ValueError("Recipe image verification needs a recipe")
    return (request.recipe.distribution, *_recipe_target(request.recipe))


def recipe_image_check(
    request: PlatformRequest,
    function: PlatformFunction | None,
    *,
    executor: CommandTaskExecutor,
    cwd: Path | None,
) -> Task[None]:
    """Compare what runs with the recipe report; no function is the control plane."""
    binding = request.recipe
    if binding is None:
        raise ValueError("Recipe image verification needs a recipe")
    if function is None:
        kind, component = "control-plane", ("control-plane", "java")
    else:
        kind = "service" if function.name in binding.services else "function"
        component = binding.functions[function.name]
    if request.backend == "k8s":
        return RecipeKubernetesImageCheckTask(
            binding.distribution,
            namespace=request.namespace,
            deployment="nanofaas-control-plane"
            if function is None
            else f"fn-{function.name}",
            component=(kind, *component),
            executor=executor,
            role=request.role,
            run_dir=binding.run_dir,
            target=cast(Resource[MinikubeTarget] | None, binding.target),
        )
    if binding.project is None:
        raise ValueError("Container recipe validation requires a Compose project")
    return RecipeImageCheckTask(
        binding.distribution,
        executor=executor,
        run_dir=binding.run_dir,
        project=binding.project,
        cwd=cwd or Path.cwd(),
        function=None if function is None else (function.name, *component),
        kind="service" if kind == "service" else "function",
    )


def add_recipe_identity_checks(
    workflow: Workflow,
    request: PlatformRequest,
    platform: Platform,
    *,
    executor: CommandTaskExecutor,
    cwd: Path | None,
    requires: tuple[Resource[Any], ...] = (),
) -> None:
    """Verify the running recipe before consumers acquire their functions.

    Keep the checks as individual steps: selection, events and journal entries
    retain their identities. Both probes own the same platform/distribution
    dependencies; Kubernetes additionally needs its captured target.
    """
    binding = request.recipe
    if binding is None:
        return
    dependencies = (*requires, *platform.resources, binding.distribution)
    workflow.add(
        RecipeMetadataCheckTask(
            binding.distribution,
            executor=executor,
            run_dir=binding.run_dir,
            endpoint=platform.endpoint,
            role=request.role,
        ),
        requires=dependencies,
    )
    if request.backend in ("k8s", "container"):
        workflow.add(
            recipe_image_check(request, None, executor=executor, cwd=cwd),
            requires=(*dependencies, *_recipe_target(binding)),
        )
