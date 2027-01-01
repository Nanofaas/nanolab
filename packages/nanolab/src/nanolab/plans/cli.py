"""Build the `cli` workflow: drive the nanofaas CLI against a real control plane.

Two shapes share the module. On the `container` backend the control plane runs
on this machine under Docker and the CLI runs beside it; on a provisioned k8s
environment the VM is created, the bootstrap tasks are retargeted at it, the
Helm release is installed, and the CLI is synced in and run from inside the VM.
"""

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import yaml
from multipass_vm_sdk import find_ssh_public_key
from sonata_engine import Resource, TaskInputs, Workflow
from sonata_tasks.command import CommandTask
from sonata_tasks.execution.bindings import RoleBindings, RoleBoundCommandTaskExecutor
from sonata_tasks.execution.models import CommandOptions
from sonata_tasks.helm import HelmReleaseSpec, helm_release_resource
from sonata_tasks.vm.ssh import find_ssh_private_key_path, ssh_command

from nanolab.application.azure import secure_stack_endpoints
from nanolab.application.functions import resolve_function
from nanolab.application.vm_provider import (
    provider_for_environment,
    vm_request_for_role,
)
from nanolab.config.environment import EnvironmentConfig
from nanolab.config.scenario import ScenarioConfig
from nanolab.core.deployment import (
    CONTROL_PLANE_NODE_PORT,
    DEFAULT_NAMESPACE,
    LOCAL_REGISTRY,
)
from nanolab.core.version import normalize_version, read_project_version
from nanolab.functions.catalog import configured_functions_root, remote_catalog_command
from nanolab.images import GHCR_REPOSITORY
from nanolab.plans import _local_control_plane
from nanolab.tasks.cli import (
    RUNTIME_CONFIG_NAMESPACE,
    CliFunction,
    CliWorkflowRequest,
    build_cli_workflow,
)
from nanolab.tasks.cli_artifacts import cli_modes
from nanolab.tasks.components.bootstrap import (
    plan_k3s_install,
    plan_repo_sync_to_vm,
    plan_vm_provision_base,
    remote_project_dir,
    retarget_bootstrap_operation,
)
from nanolab.tasks.components.context import ScenarioExecutionContext
from nanolab.tasks.components.helm import control_plane_helm_values, helm_set_args
from nanolab.tasks.components.images import control_image
from nanolab.tasks.components.operations import (
    RemoteCommandOperation,
    ScenarioOperation,
)
from nanolab.tasks.compose import local_registry
from nanolab.tasks.containerd_maven import repository_for_build
from nanolab.tasks.containerd_rootless import (
    control_plane_resource,
    registry_resource,
    run_for_environment,
)
from nanolab.tasks.control_plane_process import control_plane_process
from nanolab.tasks.provisioning.resources import provisioned_vm
from nanolab.tasks.vm.models import VmInfo, VmRequest
from nanolab.workspace.paths import platform_root

LOCAL_ENDPOINT = _local_control_plane.ENDPOINT
# The runtime-config module carries both the admin API `control-plane config`
# drives and the `control-plane` namespace it patches, so nothing else has to be
# built in for the check to have something to talk to.
LOCAL_CONTROL_PLANE_BUILD_ARGV = (
    "./gradlew",
    ":control-plane:bootJar",
    "-PcontrolPlaneModules=container-deployment-provider,runtime-config",
    "--no-daemon",
)

# The provisioned k8s path runs the CLI *inside* the VM: the Helm chart exposes
# the control plane as a NodePort, so the CLI never needs to discover an
# external URL or fight a cloud provider's firewall.
PROVISIONED_ENDPOINT = f"http://127.0.0.1:{CONTROL_PLANE_NODE_PORT}"

# Nothing in this workflow reads a local registry: images come from GHCR, and the
# two bootstrap planners that consumed this value are not reused (see
# `_BOOTSTRAP_STEPS`). It survives only because `ScenarioExecutionContext` requires
# the field, and because `control_image()` is the canonical source of the image's
# name — `_published_image` keeps the name and discards this prefix.
_LOCAL_REGISTRY = LOCAL_REGISTRY
_HELM_CHART = "deploy/helm/nanofaas"
_HELM_RELEASE = "control-plane"
_FUNCTION_READINESS_TIMEOUT_SECONDS = 120

# The CLI is built on the host and run inside the VM, and the repository sync
# obeys nanoFaaS' .gitignore, which excludes every build directory — so the
# binary this workflow exists to exercise is the one thing the sync cannot
# carry. It gets its own step.
_CLI_INSTALL_DIR = "clients/cli/build/install"

# (task title, planner) — the bootstrap sequence the CLI-provisioned workflow
# reuses from the legacy provisioning components. Titles are chosen so their
# compiled slug matches the plan's expected topology; they are not always the
# planner's own `summary`.
#
# The legacy sequence also starts a local registry and points k3s at it, because
# `validate` builds its images on the spot and pushes them there. This workflow
# pulls published images from GHCR instead, so both of those steps would set up
# a registry nothing ever reads. They are deliberately not reused.
_BOOTSTRAP_STEPS: tuple[
    tuple[str, Callable[..., tuple[ScenarioOperation, ...]]], ...
] = (
    ("Provision base VM dependencies", plan_vm_provision_base),
    ("Install k3s", plan_k3s_install),
    ("Sync repository into VM", plan_repo_sync_to_vm),
)


def _local_control_plane_resource(
    repo_root: Path,
    *,
    build_root: Path | None = None,
    requires: tuple[Resource[Any], ...] = (),
) -> Resource:
    """Build the resource for the control plane this machine runs under Docker.

    The admin runtime-config API is switched on, because this workflow exercises
    `nanofaas control-plane config` against it.
    """
    return replace(
        control_plane_process(
            title="Acquire local control plane",
            argv=_local_control_plane.argv(
                repo_root, build_root=build_root, admin_runtime_config=True
            ),
            cwd=build_root or repo_root,
            ready=_local_control_plane.ready,
        ),
        requires=requires,
    )


def _placeholder_context(
    repo_root: Path, vm_request: VmRequest
) -> ScenarioExecutionContext:
    """Build a context able to plan bootstrap operations before a VM exists.

    Only `vm_request.host` is genuinely unknown at this point; the ansible/rsync
    planners only read `user`/`home`, which are already fixed by the request.
    """
    return ScenarioExecutionContext(
        repo_root=repo_root,
        scenario_name="cli-provision",
        runtime="java",
        namespace=None,
        local_registry=_LOCAL_REGISTRY,
        resolved_scenario=None,
        vm_request=vm_request,
        cleanup_vm=False,
    )


def _resolved_context(
    context: ScenarioExecutionContext, info: VmInfo
) -> ScenarioExecutionContext:
    resolved_request = context.vm_request.model_copy(
        update={
            "lifecycle": "external",
            "host": info.host,
            "user": info.user,
            "home": info.home,
        }
    )
    return cast(ScenarioExecutionContext, replace(context, vm_request=resolved_request))


def _bootstrap_tasks(
    *,
    repo_root: Path,
    vm_request: VmRequest,
    vm: Resource[VmInfo],
    executor: RoleBoundCommandTaskExecutor,
) -> tuple[CommandTask, ...]:
    """Build the bootstrap provisioning steps, retargeted at the resolved VM.

    Each planner runs once, eagerly, against a placeholder context (no VM is up
    yet). The resulting operation's argv is then re-resolved at run time — once
    the VM resource has produced a real `VmInfo` — via `retarget_bootstrap_operation`,
    the same helper the legacy cloud-provider path already uses.
    """
    deployment = platform_root(repo_root) or repo_root
    if not (deployment / _HELM_CHART / "Chart.yaml").is_file():
        raise ValueError(
            "Set NANOFAAS_PLATFORM_ROOT to the checkout with the Helm chart"
        )
    placeholder_context = _placeholder_context(deployment, vm_request)
    private_key: Path | None = None
    private_key_resolved = False

    def resolve_private_key() -> Path | None:
        nonlocal private_key, private_key_resolved
        if not private_key_resolved:
            private_key = find_ssh_private_key_path(find_ssh_public_key())
            private_key_resolved = True
        return private_key

    tasks: list[CommandTask] = []
    for title, planner in _BOOTSTRAP_STEPS:
        (raw_operation,) = planner(placeholder_context, discover_private_key=False)
        if not isinstance(raw_operation, RemoteCommandOperation):
            raise TypeError(
                f"bootstrap operation is not a remote command: {raw_operation}"
            )
        base_operation = raw_operation

        def resolve_argv(
            inputs: TaskInputs,
            *,
            base_operation: RemoteCommandOperation = base_operation,
        ) -> tuple[str, ...]:
            info = inputs.resource(vm)
            retargeted = retarget_bootstrap_operation(
                base_operation,
                context=_resolved_context(placeholder_context, info),
                host=info.host,
                private_key=resolve_private_key(),
            )
            return retargeted.argv

        tasks.append(
            CommandTask(
                title=title,
                argv=resolve_argv,
                executor=executor,
                role="host",
                options=CommandOptions(env=base_operation.env),
                semantic_key=f"nanolab.cli.bootstrap:{title}",
            )
        )

    def resolve_cli_sync_argv(inputs: TaskInputs) -> tuple[str, ...]:
        info = inputs.resource(vm)
        destination = remote_project_dir(
            vm_request.model_copy(update={"user": info.user, "home": info.home})
        )
        # `--relative` with the `/./` marker recreates clients/cli/build/install
        # under the destination, so nothing has to mkdir -p ahead of it.
        return (
            "rsync",
            "-az",
            "--delete",
            "--relative",
            "-e",
            ssh_command(private_key_path=resolve_private_key()),
            f"{repo_root}/./{_CLI_INSTALL_DIR}/",
            f"{info.user}@{info.host}:{destination}/",
        )

    tasks.append(
        CommandTask(
            title="Sync nanofaas CLI into VM",
            argv=resolve_cli_sync_argv,
            executor=executor,
            role="host",
            semantic_key="nanolab.cli.sync-cli:v1",
        )
    )
    return tuple(tasks)


def _published_tags(repo_root: Path) -> tuple[str, str]:
    """Resolve the control plane and catalog independently for provisioned CLI runs."""
    deployment = platform_root(repo_root) or repo_root
    manifest = deployment / "release/images.yaml"
    if manifest.is_file():
        versions = yaml.safe_load(manifest.read_bytes())
        return (
            normalize_version(versions["java"])[1],
            normalize_version(versions["functions"])[1],
        )
    bom = deployment / "bom.yaml"
    if bom.is_file():
        version = yaml.safe_load(bom.read_bytes())["version"]
        if version != "0.25.0":
            raise ValueError(f"Missing {manifest} for platform {version}")
    else:
        version = read_project_version(repo_root)
    _, tag = normalize_version(version)
    return tag, tag


def _published_image(image: str, version_tag: str) -> str:
    target = image.rsplit("/", 1)[-1].split(":", 1)[0]
    return f"{GHCR_REPOSITORY}/{target}:{version_tag}"


def _control_plane_helm_resource(
    *,
    namespace: str,
    control_plane_image: str,
    executor: RoleBoundCommandTaskExecutor,
    vm: Resource[VmInfo],
) -> Resource[HelmReleaseSpec]:
    """Build the Helm release that runs the control plane inside the VM.

    This workflow verifies the CLI end-to-end, not the control plane build: it
    uses the official image release matching the product checkout. A freshly
    provisioned VM's local registry is empty, and this workflow deliberately
    has no image build/push phase.
    """
    values = control_plane_helm_values(
        namespace=namespace,
        control_plane_image=control_plane_image,
        expose_node_port=True,
        # The released JVM image carries every module, so the runtime-config admin
        # API is one property away; the CLI's `control-plane config` commands are
        # unreachable without it.
        admin_runtime_config=True,
    )
    spec = HelmReleaseSpec(
        release=_HELM_RELEASE,
        chart=_HELM_CHART,
        namespace=namespace,
        values=helm_set_args(values),
    )
    resource = helm_release_resource(
        spec, executor=executor, role="stack", requires=(vm,)
    )
    # Retitled so the compiled id reads "acquire-control-plane-helm-release":
    # `helm_release_resource`'s own title is generic ("Acquire Helm release
    # <name>"), but this workflow's topology names the release by what it's for.
    return replace(resource, title="Acquire control-plane Helm release")


def _stack_vm_request(environment: EnvironmentConfig) -> VmRequest:
    if environment.provider == "local":
        raise ValueError("a non-local environment is required")
    return vm_request_for_role(environment, "stack", loadtest=False)


def _build_k8s_plan(
    config: ScenarioConfig,
    bindings: RoleBindings,
    *,
    namespace: str,
    repo_root: Path,
    environment: EnvironmentConfig | None,
    orchestrator_factory: Callable[[Path], Any] | None,
) -> Workflow:
    if environment is None or environment.provider == "local":
        raise ValueError("k8s cli runs on a VM; a local cluster needs a recipe")
    vm_request = _stack_vm_request(environment)
    orchestrator = provider_for_environment(
        environment, repo_root, orchestrator_factory=orchestrator_factory
    )

    def after_ensure(_info: VmInfo) -> None:
        if (
            environment.provider == "azure"
            and environment.azure is not None
            and environment.azure.operator_source_cidr
        ):
            secure_stack_endpoints(environment, orchestrator, vm_request, None)

    vm = provisioned_vm(
        title="Acquire stack VM",
        request=vm_request,
        provider=orchestrator,
        after_ensure=after_ensure,
        external=environment.provider == "external",
    )

    executor = RoleBoundCommandTaskExecutor(bindings)
    bootstrap = _bootstrap_tasks(
        repo_root=repo_root, vm_request=vm_request, vm=vm, executor=executor
    )
    control_tag, function_tag = _published_tags(repo_root)
    functions_root = configured_functions_root() or repo_root
    helm = _control_plane_helm_resource(
        namespace=namespace,
        control_plane_image=_published_image(
            # The plain tag is the native build, which has no runtime-config admin
            # API: Spring decides which components exist while it is compiled.
            control_image(_LOCAL_REGISTRY),
            f"{control_tag}-jvm",
        ),
        executor=executor,
        vm=vm,
    )

    functions = tuple(
        CliFunction(
            name=resolved.name,
            image=_published_image(resolved.image, function_tag),
            payload=json.dumps(
                json.loads(resolved.payload)["input"], separators=(",", ":")
            ),
            resources=resolved.resources,
            # Use the existing catalog images without building them on the VM.
            build_argv=None,
        )
        for key in config.functions
        for resolved in (resolve_function(config, key, source_root=functions_root),)
    )
    request = CliWorkflowRequest(
        functions=functions,
        cli_role="stack",
        build_role="host",
        endpoint=PROVISIONED_ENDPOINT,
        namespace=namespace,
        runtime_config_namespace=RUNTIME_CONFIG_NAMESPACE,
    )
    return build_cli_workflow(
        request,
        bindings,
        cwd=repo_root,
        bootstrap=bootstrap,
        bootstrap_requires=(vm,),
        function_requires=(helm,),
        readiness_timeout_seconds=_FUNCTION_READINESS_TIMEOUT_SECONDS,
    )


def _cli_functions(
    config: ScenarioConfig,
    source_root: Path | None,
    command: Callable[[tuple[str, ...]], tuple[str, ...]],
) -> tuple[CliFunction, ...]:
    """Resolve the scenario's functions; `command` places their builds."""
    functions = []
    for key in config.functions:
        resolved = resolve_function(config, key, source_root=source_root)
        image_build = resolved.image_build_argv
        functions.append(
            CliFunction(
                name=resolved.name,
                image=resolved.image,
                payload=json.dumps(
                    json.loads(resolved.payload)["input"], separators=(",", ":")
                ),
                resources=resolved.resources,
                build_argv=command(resolved.build_argv),
                image_build_argv=command(image_build) if image_build else None,
            )
        )
    return tuple(functions)


def _build_containerd_plan(
    config: ScenarioConfig,
    bindings: RoleBindings,
    *,
    repo_root: Path,
    environment: EnvironmentConfig | None,
    namespace: str,
) -> Workflow:
    maven_repository = repository_for_build(environment)
    run = run_for_environment(repo_root, environment)
    executor = RoleBoundCommandTaskExecutor(bindings)
    registry = registry_resource(run, executor=executor, role="stack")
    control = control_plane_resource(
        run,
        executor=executor,
        role="stack",
        requires=(registry,),
        admin_runtime_config=True,
    )
    functions = _cli_functions(config, repo_root, remote_catalog_command)
    request = CliWorkflowRequest(
        functions=functions,
        cli_role="stack",
        build_role="stack",
        endpoint="http://127.0.0.1:8080",
        namespace=namespace,
        push_function_images=True,
        runtime_config_namespace=RUNTIME_CONFIG_NAMESPACE,
    )
    return build_cli_workflow(
        request,
        bindings,
        cwd=repo_root,
        control_plane_build_argv=(
            "./gradlew",
            ":control-plane:bootJar",
            "-PcontrolPlaneModules=containerd-deployment-provider,runtime-config",
            "-PcontainerdMavenLocal=true",
            f"-Dmaven.repo.local={maven_repository}",
            "--no-daemon",
        ),
        requires=(registry, control),
        function_requires=(control,),
        push_requires=(registry,),
    )


def build_cli_plan(  # NOSONAR (S3776): selects one complete deployment graph
    config: ScenarioConfig,
    bindings: RoleBindings,
    *,
    namespace: str = DEFAULT_NAMESPACE,
    repo_root: Path | None = None,
    environment: EnvironmentConfig | None = None,
    orchestrator_factory: Callable[[Path], Any] | None = None,
    run_dir: Path | None = None,
    build_root: Path | None = None,
    distribution: Path | None = None,
    cli_distribution: Path | None = None,
) -> Workflow:
    """Compile the CLI scenario into a Sonata workflow.

    Picks the deployment graph the scenario asks for: the container backend
    starts a control plane on the host and runs the CLI beside it, while a
    non-local environment is handled by `_build_k8s_plan`, which provisions the
    VM and runs the CLI from inside it.

    `build_root` is where the host's builds land when they run in a staged
    copy of the checkout; the control plane this plan starts runs from there.
    """
    if config.workflow != "cli":
        raise ValueError("CLI plan requires a cli scenario")
    root = repo_root or Path.cwd()

    if cli_distribution is not None and distribution is None:
        raise ValueError("--cli-distribution requires --distribution")
    if distribution is not None:
        from nanolab.plans.cli_distribution import build_distribution_plan

        if (
            config.backend != "container"
            or config.functions != ["word-stats-java"]
            or config.recipe_profile is not None
            or config.cli_runtime != "jvm"
            or (environment is not None and environment.provider != "local")
        ):
            raise ValueError(
                "--distribution requires the local cli-contract-container scenario"
            )
        return build_distribution_plan(
            root, distribution, cli_distribution, bindings, run_dir
        )

    cli_modes(config.cli_runtime)
    if config.recipe_profile is not None:
        from nanolab.plans.cli_recipe import build_recipe_cli_plan
        from nanolab.workspace.paths import operator_workspace_root

        return build_recipe_cli_plan(
            config,
            bindings,
            repo_root=root,
            environment=environment,
            run_dir=run_dir or operator_workspace_root() / "runs/cli-preview",
        )
    if config.cli_runtime != "jvm":
        raise ValueError("native/parity CLI requires a local Kubernetes recipe")
    if config.backend == "containerd":
        return _build_containerd_plan(
            config,
            bindings,
            repo_root=root,
            environment=environment,
            namespace=namespace,
        )
    if config.backend != "container":
        return _build_k8s_plan(
            config,
            bindings,
            namespace=namespace,
            repo_root=root,
            environment=environment,
            orchestrator_factory=orchestrator_factory,
        )
    functions_root = configured_functions_root() or repo_root
    functions = _cli_functions(config, functions_root, lambda argv: argv)
    request = CliWorkflowRequest(
        functions=functions,
        endpoint=LOCAL_ENDPOINT,
        namespace=namespace,
        push_function_images=True,
        runtime_config_namespace=RUNTIME_CONFIG_NAMESPACE,
    )
    registry = local_registry(RoleBoundCommandTaskExecutor(bindings))[1]
    return build_cli_workflow(
        request,
        bindings,
        cwd=root,
        control_plane_build_argv=LOCAL_CONTROL_PLANE_BUILD_ARGV,
        requires=(
            registry,
            _local_control_plane_resource(
                root, build_root=build_root, requires=(registry,)
            ),
        ),
        push_requires=(registry,),
    )
