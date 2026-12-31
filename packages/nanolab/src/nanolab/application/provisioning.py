"""Provisioning: translate nanolab config onto sonata_tasks provisioning resources."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

import yaml
from sonata_tasks.vm.azure import AzureVmProvider
from sonata_tasks.vm.proxmox import ProxmoxVmProvider

from nanolab.application.vm_provider import (
    provider_for_environment,
    vm_request_for_role,
)
from nanolab.config import EnvironmentConfig, ScenarioConfig
from nanolab.config.environment import (
    ExecutionRole,
    require_experiment_environment,
    require_offload_environment,
)
from nanolab.functions.catalog import configured_functions_root
from nanolab.release.environment import secure_release_endpoints
from nanolab.tasks.components.bootstrap import (
    plan_assets_sync_to_vm,
    plan_chart_sync_to_vm,
    plan_containerd_launcher_sync_to_vm,
    plan_containerd_maven_sync_to_vm,
    plan_containerd_rootless_install,
    plan_k3s_configure_registry,
    plan_k3s_install,
    plan_loadtest_install_k6,
    plan_registry_ensure_container,
    plan_repo_sync_to_vm,
    plan_sdk_tools_install,
    plan_vm_provision_base,
    retarget_bootstrap_operation,
)
from nanolab.tasks.components.context import ScenarioExecutionContext
from nanolab.tasks.components.operations import (
    RemoteCommandOperation,
    ScenarioOperation,
)
from nanolab.tasks.containerd_maven import (
    checkout_coordinates,
    platform_coordinates,
    remote_repository_path,
    require_platform_plugin,
    requires_containerd_maven,
    stage_snapshot_repository,
)
from nanolab.tasks.provisioning import (
    ProvisionedRole,
    provision_roles,
    remote_operations,
    scenario_context,
)
from nanolab.tasks.provisioning.providers import command_provider_for
from nanolab.tasks.vm.models import VmRequest
from nanolab.workspace.git import git_output
from nanolab.workspace.paths import ToolPaths, bundled_assets_root, platform_root


def _request(
    environment: EnvironmentConfig, role: ExecutionRole, *, loadtest: bool
) -> VmRequest:
    return vm_request_for_role(environment, role, loadtest=loadtest)


def _catalog_operations(
    scenario: ScenarioConfig, *, loadgen: bool = False
) -> tuple[RemoteCommandOperation, ...]:
    """Check out the verified public catalog without transferring local Git data."""
    if scenario.workflow not in {
        "loadtest",
        "offload-loadtest",
        "idle-reactivation",
        "validate",
        "cli",
        "module-cost",
        "soak",
    }:
        return ()
    if scenario.recipe_profile is not None and scenario.payload_profile is None:
        return ()
    root = configured_functions_root()
    if not root:
        return ()
    if git_output(root, "status", "--porcelain"):
        raise ValueError("Remote builds require a clean functions catalog")
    revision = git_output(root, "rev-parse", "HEAD").decode().strip()
    command = """
set -eu
dir="$HOME/nanolab-catalog"
if [ ! -e "$dir" ]; then
    git init -q "$dir"
    git -C "$dir" remote add origin https://github.com/Nanofaas/nanofaas-functions
fi
cd "$dir"
test "$(git remote get-url origin)" = https://github.com/Nanofaas/nanofaas-functions
test -z "$(git status --porcelain)"
git fetch --depth=1 origin "$1"
git checkout -q --detach "$1"
test "$(git rev-parse HEAD)" = "$1"
"""
    if not loadgen:
        command += "git submodule update --init -- .nanofaas/sdk\n"
    return (
        RemoteCommandOperation(
            operation_id="catalog.checkout",
            summary="Stage pinned function inputs",
            argv=("sh", "-ec", command, "catalog", revision),
            execution_target="vm",
        ),
    )


def sdk_tools(scenario: ScenarioConfig) -> tuple[str, ...]:
    """Name the languages whose own tool must be on the machine that builds."""
    if configured_functions_root() is None:
        return ()
    needed = {key.rsplit("-", 1)[-1] for key in scenario.functions}
    if scenario.recipe_profile is not None:
        recipe = yaml.safe_load(scenario.recipe_profile.read_text())
        mode = recipe["controlPlane"]["build"]["mode"]
        needed.add(mode)
        if mode == "rust" and scenario.backend == "containerd":
            needed.add("protoc")
    return tuple(sorted(needed & {"go", "javascript", "protoc", "rust"}))


def _stack_operations(
    scenario: ScenarioConfig,
    context: ScenarioExecutionContext,
    *,
    dedicated_loadgen: bool,
    include_repo_sync: bool = True,
    maven_source: Path | None = None,
    maven_destination: Path | None = None,
) -> tuple[RemoteCommandOperation, ...]:
    if scenario.backend == "containerd" and context.vm_request.user == "root":
        raise ValueError("containerd backend requires an unprivileged VM user")
    planners: list[
        Callable[[ScenarioExecutionContext], tuple[ScenarioOperation, ...]]
    ] = [plan_vm_provision_base]
    if scenario.load_profile == "experiment-02":
        # Docker and the registry, no Kubernetes: experiment 02 measures complete
        # platforms on Docker, and k3s would sit beside them using the budget's
        # host. Its cgroup slices are set up by `compare`, on the VM, afterwards.
        planners.append(plan_registry_ensure_container)
    elif scenario.backend == "k8s" or (
        scenario.workflow in ("loadtest", "release")
        and scenario.backend != "containerd"
    ):
        planners.extend(
            [
                plan_k3s_install,
                plan_registry_ensure_container,
                plan_k3s_configure_registry,
            ]
        )
    if scenario.backend == "containerd":
        planners.extend([plan_assets_sync_to_vm, plan_containerd_rootless_install])
        if scenario.workflow != "validate" or scenario.recipe_profile is None:
            planners.append(plan_containerd_launcher_sync_to_vm)
    if (
        scenario.workflow in {"loadtest", "offload-loadtest"} and not dedicated_loadgen
    ) or (scenario.workflow == "validate" and scenario.backend == "k8s"):
        planners.append(plan_loadtest_install_k6)
        if scenario.backend != "containerd":
            planners.append(plan_assets_sync_to_vm)
    if include_repo_sync:
        planners.append(plan_repo_sync_to_vm)
        if plan_k3s_install in planners:
            planners.append(plan_chart_sync_to_vm)
    operations = tuple(
        operation for planner in planners for operation in planner(context)
    )
    if maven_source is not None and maven_destination is not None:
        operations += plan_containerd_maven_sync_to_vm(
            context, source=maven_source, destination=maven_destination
        )
    if include_repo_sync:
        operations += _catalog_operations(scenario)
        tools, catalog = sdk_tools(scenario), configured_functions_root()
        if tools and catalog is not None:
            operations += plan_sdk_tools_install(context, tools, catalog)
        elif scenario.rust_comparison:
            # The platform BOM can supply the function without a local catalog.
            operations += plan_sdk_tools_install(context, ("rust",), None)
    return remote_operations(operations)


def _role_requests_and_operations(
    provider: Any,
    scenario: ScenarioConfig,
    environment: EnvironmentConfig,
    *,
    repo_root: Path,
    maven_source: Path | None = None,
    role_providers: dict[str, Any] | None = None,
) -> list[tuple[ExecutionRole, VmRequest, tuple[RemoteCommandOperation, ...]]]:
    """Build the per-role (role, request, operations) triples."""
    loadtest_workflow = scenario.workflow in (
        "loadtest",
        "offload-loadtest",
        "release",
        "idle-reactivation",
        "module-cost",
    )
    dedicated_loadgen = loadtest_workflow and "loadgen" in environment.roles
    dedicated_cloud = (
        scenario.workflow == "offload-loadtest" and "cloud" in environment.roles
    )
    dedicated_arm = "arm-builder" in environment.roles
    assets_root = bundled_assets_root()

    def context_for(request: VmRequest) -> ScenarioExecutionContext:
        # Plan against the resolved-equivalent request: after ensure the request
        # carries lifecycle "external" and the connection host, and the planners
        # build inventories and rsync targets from exactly those two fields.
        resolved = request.model_copy(
            update={
                "lifecycle": "external",
                "host": request.host or f"{request.name}.internal",
            }
        )
        return scenario_context(repo_root, resolved, assets_root)

    def retarget(
        context: ScenarioExecutionContext,
        operations: tuple[RemoteCommandOperation, ...],
        *,
        role: ExecutionRole = "stack",
    ) -> tuple[RemoteCommandOperation, ...]:
        role_provider = (role_providers or {}).get(role, provider)
        if environment.role_provider(role) not in {"azure", "proxmox"}:
            return operations
        if isinstance(role_provider, (AzureVmProvider, ProxmoxVmProvider)):
            # Real cloud providers re-retarget inside provision_roles, after
            # ensure, from the resolved request; their endpoint helpers need
            # the VM to exist, so they must not be called here.
            return operations
        request = context.vm_request
        if environment.role_provider(role) == "proxmox":
            host, port = role_provider.ssh_endpoint(request)
        else:
            host, port = role_provider.connection_host(request), None
        private_key = role_provider.ssh_private_key_path(request)
        return tuple(
            retarget_bootstrap_operation(
                operation,
                context=context,
                host=host,
                port=port,
                private_key=private_key,
            )
            for operation in operations
        )

    triples: list[
        tuple[ExecutionRole, VmRequest, tuple[RemoteCommandOperation, ...]]
    ] = []

    stack_request = _request(environment, "stack", loadtest=loadtest_workflow)
    stack_context = context_for(stack_request)
    triples.append(
        (
            "stack",
            stack_request,
            retarget(
                stack_context,
                _stack_operations(
                    scenario,
                    stack_context,
                    dedicated_loadgen=dedicated_loadgen,
                    include_repo_sync=scenario.workflow != "release",
                    maven_source=maven_source,
                    maven_destination=(
                        remote_repository_path(environment)
                        if maven_source is not None
                        else None
                    ),
                ),
            ),
        )
    )

    if dedicated_loadgen:
        loadgen_request = _request(environment, "loadgen", loadtest=True)
        loadgen_context = context_for(loadgen_request)
        triples.append(
            (
                "loadgen",
                loadgen_request,
                retarget(
                    loadgen_context,
                    remote_operations(
                        (
                            *plan_loadtest_install_k6(loadgen_context),
                            *plan_assets_sync_to_vm(loadgen_context),
                            *_catalog_operations(scenario, loadgen=True),
                            *(
                                plan_repo_sync_to_vm(loadgen_context)
                                if scenario.workflow != "release"
                                else ()
                            ),
                        )
                    ),
                ),
            )
        )

    if dedicated_cloud:
        cloud_request = _request(environment, "cloud", loadtest=True)
        cloud_context = context_for(cloud_request)
        triples.append(
            (
                "cloud",
                cloud_request,
                retarget(
                    cloud_context,
                    _stack_operations(
                        scenario,
                        cloud_context,
                        dedicated_loadgen=True,
                    ),
                    role="cloud",
                ),
            )
        )

    if dedicated_arm:
        arm_request = _request(environment, "arm-builder", loadtest=False)
        arm_context = context_for(arm_request)
        triples.append(
            (
                "arm-builder",
                arm_request,
                remote_operations(plan_vm_provision_base(arm_context)),
            )
        )

    if scenario.load_profile == "experiment-02" and "faasd" in environment.roles:
        # The faasd installer owns its containerd-only bootstrap; the stack
        # playbook would install Docker on this dedicated machine.
        triples.append(("faasd", _request(environment, "faasd", loadtest=True), ()))

    return triples


@contextmanager
def provision_environment(
    scenario: ScenarioConfig,
    environment: EnvironmentConfig,
    *,
    repo_root: Path,
    orchestrator_factory: Callable[[Path], Any] | None = None,
    post_ensure_verifier: Callable[[ExecutionRole, VmRequest], None] | None = None,
    keep: bool = False,
) -> Generator[None, None, None]:
    """Bring up every role the scenario needs, and tear them down on exit.

    Rejects a local environment, which has no machines to provision. On Azure
    with an operator CIDR, the stack's endpoints are bounded to it once the
    stack is up. `keep` and `orchestrator_factory` are forwarded to the
    underlying provisioning so a caller can leave the machines running or swap
    the provider for a test.
    """
    if scenario.offload_experiment is not None:
        require_experiment_environment(environment)
    if scenario.workflow == "offload-loadtest":
        require_offload_environment(environment)
    if environment.provider == "local":
        raise ValueError("a non-local environment is required")
    if scenario.backend == "containerd" and environment.provider != "multipass":
        raise ValueError(
            "containerd auto-provisioning requires a disposable Multipass VM"
        )
    if scenario.backend == "containerd" and environment.target("stack").user == "root":
        raise ValueError("containerd backend requires an unprivileged VM user")
    if (
        scenario.workflow == "offload-loadtest"
        and environment.azure is not None
        and environment.azure.operator_source_cidr is None
    ):
        environment = environment.model_copy(
            update={
                "azure": environment.azure.model_copy(
                    update={"operator_source_cidr": "auto"}
                )
            }
        )
    if scenario.workflow == "module-cost":
        from nanolab.config.module_cost import require_module_environment

        require_module_environment(environment)
    provider = provider_for_environment(
        environment, repo_root, orchestrator_factory=orchestrator_factory
    )
    role_providers = {
        role: command_provider_for(vm_request_for_role(environment, role), repo_root)
        for role, target in environment.roles.items()
        if target.provider is not None
    }
    with TemporaryDirectory(prefix="nanolab-containerd-maven-") as staging:
        maven_source = None
        if requires_containerd_maven(scenario):
            if environment.containerd_maven_repository is None:
                raise ValueError(
                    "containerdMavenRepository must point to an isolated "
                    "host Maven repository"
                )
            maven_source = Path(staging) / "maven"
            if (
                scenario.workflow == "validate"
                and scenario.recipe_profile is not None
                and (
                    (repo_root / "bom.yaml").is_file()
                    or configured_functions_root() is not None
                )
            ):
                platform = platform_root(repo_root) or repo_root
                require_platform_plugin(platform)
                coordinates = platform_coordinates(platform)
            else:
                coordinates = checkout_coordinates(repo_root)
            stage_snapshot_repository(
                environment.containerd_maven_repository,
                maven_source,
                coordinates=coordinates,
            )

        roles: list[ProvisionedRole] = []
        for role, request, operations in _role_requests_and_operations(
            provider,
            scenario,
            environment,
            repo_root=repo_root,
            maven_source=maven_source,
            role_providers=role_providers,
        ):
            roles.append(
                ProvisionedRole(role=role, request=request, operations=operations)
            )

        loadgen_request = next(
            (entry.request for entry in roles if entry.role == "loadgen"), None
        )

        stack_request = next(entry.request for entry in roles if entry.role == "stack")

        def after_ensure(role: str, request: VmRequest) -> None:
            if post_ensure_verifier is not None:
                post_ensure_verifier(cast(ExecutionRole, role), request)
            # `azure is not None` is guaranteed by EnvironmentConfig's validation for
            # this provider; saying it here is what lets the checker follow.
            if (
                role in {"stack", "faasd", "cloud"}
                and environment.role_provider(cast(ExecutionRole, role)) == "azure"
                and environment.azure is not None
                and environment.azure.operator_source_cidr
            ):
                secure_release_endpoints(
                    environment,
                    role_providers.get(role, provider),
                    request,
                    loadgen_request if environment.provider == "azure" else None,
                    # Hybrid VMs share the controller's public NAT.
                    additional_requests=(stack_request,)
                    if role == "cloud" and environment.provider == "azure"
                    else (),
                )

        with provision_roles(
            provider,
            tuple(roles),
            repo_root=repo_root,
            assets_root=bundled_assets_root(),
            keep=keep,
            after_ensure=after_ensure,
            role_providers=role_providers,
        ):
            yield


def provisioning_context(
    scenario_config: ScenarioConfig,
    environment_config: EnvironmentConfig,
    paths: ToolPaths,
    keep: bool,
) -> AbstractContextManager[object]:
    """Return the provisioning a run of this scenario needs, or none.

    Releases and k8s cli workflows provision their own machines, and
    a local environment has none to provision.
    """
    if (
        scenario_config.workflow != "release"
        and environment_config.provider != "local"
        and not (scenario_config.workflow == "cli" and scenario_config.backend == "k8s")
    ):
        return provision_environment(
            scenario_config,
            environment_config,
            repo_root=paths.nanofaas_root,
            keep=keep,
        )
    return nullcontext()
