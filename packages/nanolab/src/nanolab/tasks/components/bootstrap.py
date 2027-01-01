"""Bootstrap operations that bring a VM to the point where nanolab can run."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import cast

from multipass_vm_sdk import find_ssh_public_key
from sonata_tasks.ansible import build_ansible_argv
from sonata_tasks.vm.ssh import find_ssh_private_key_path, ssh_command

from nanolab.core.deployment import DEFAULT_NAMESPACE, REGISTRY_CONTAINER_NAME
from nanolab.tasks.components.context import ScenarioExecutionContext
from nanolab.tasks.components.operations import RemoteCommandOperation
from nanolab.tasks.infra.ansible import bundled_ansible_root
from nanolab.tasks.vm.models import VmRequest
from nanolab.tasks.vm.sync import repo_rsync_command
from nanolab.workspace.paths import platform_root

_ASSETS_SYNC_TO_VM = "assets.sync_to_vm"
_LAUNCHER_SYNC = "containerd.launcher.sync_to_vm"
_CHART_SYNC = "platform.chart.sync_to_vm"


def _remote_home(vm_request: VmRequest) -> str:
    if vm_request.home:
        return vm_request.home
    if vm_request.user == "root":
        return "/root"
    return f"/home/{vm_request.user}"


def remote_project_dir(vm_request: VmRequest) -> str:
    """Where the repository lands on the VM, whatever the provider.

    Public because it is not only rsync's destination: anything running a command
    against the checkout has to say so explicitly. The executor's default working
    directory is this path only on multipass — on Azure and Proxmox it is the home
    directory one level above.
    """
    return f"{_remote_home(vm_request)}/nanofaas"


def _remote_chart_dir(vm_request: VmRequest) -> str:
    return f"{_remote_home(vm_request)}/nanolab-helm"


def platform_chart(vm_request: VmRequest, repo_root: Path) -> str:
    """Where the Helm chart is on the VM: the platform may be its own checkout."""
    if platform_root(repo_root) == repo_root:
        return f"{remote_project_dir(vm_request)}/deploy/helm/nanofaas"
    return f"{_remote_chart_dir(vm_request)}/nanofaas"


# Retained for the existing call sites inside this module.
_remote_project_dir = remote_project_dir


def remote_assets_dir(vm_request: VmRequest) -> str:
    """Return the directory the tooling assets are synced into on the VM."""
    return f"{_remote_home(vm_request)}/nanolab-assets"


def _kubeconfig_path(vm_request: VmRequest) -> str:
    return f"{_remote_home(vm_request)}/.kube/config"


def _inventory_target(vm_request: VmRequest) -> str:
    if vm_request.lifecycle == "external":
        if vm_request.host is None:
            raise ValueError("external VM lifecycle requires a host")
        return f"{vm_request.host},"
    return f"<multipass-ip:{vm_request.name or DEFAULT_NAMESPACE}>,"


def _frozen_env(env: Mapping[str, str] | None = None) -> Mapping[str, str]:
    return MappingProxyType(dict(env or {}))


def ansible_operation(
    *,
    context: ScenarioExecutionContext,
    operation_id: str,
    summary: str,
    playbook: Path,
    extra_vars: Mapping[str, str],
    discover_private_key: bool = True,
    env: Mapping[str, str] = MappingProxyType({}),
) -> RemoteCommandOperation:
    """Plan one playbook run against the context's VM; `env` overrides the config."""
    ansible_root = bundled_ansible_root()
    private_key = (
        find_ssh_private_key_path(find_ssh_public_key())
        if discover_private_key
        else None
    )
    command = build_ansible_argv(
        playbook=playbook,
        inventory=_inventory_target(context.vm_request),
        user=context.vm_request.user,
        private_key_path=private_key,
        extra_vars=extra_vars,
    )
    return RemoteCommandOperation(
        operation_id=operation_id,
        summary=summary,
        argv=command,
        env=_frozen_env({"ANSIBLE_CONFIG": str(ansible_root / "ansible.cfg"), **env}),
    )


def base_provision_vars(
    user: str, *, install_uv: bool = False, runtime_only: bool = False
) -> dict[str, str]:
    """Variables shared by planned and acquired-VM bootstrap paths."""
    return {
        "install_helm": str(not runtime_only).lower(),
        "install_build_tools": str(not runtime_only).lower(),
        "install_uv": str(install_uv).lower(),
        "helm_version": "3.16.4",
        "vm_user": user,
    }


def plan_vm_provision_base(
    context: ScenarioExecutionContext,
    *,
    discover_private_key: bool = True,
    install_uv: bool = False,
    runtime_only: bool = False,
) -> tuple[RemoteCommandOperation, ...]:
    """Install the base dependencies every VM needs, Helm and optionally uv."""
    return (
        ansible_operation(
            context=context,
            operation_id="vm.provision_base",
            summary="Provision base VM dependencies",
            playbook=bundled_ansible_root() / "playbooks" / "provision-base.yml",
            extra_vars=base_provision_vars(
                context.vm_request.user,
                install_uv=install_uv,
                runtime_only=runtime_only,
            ),
            discover_private_key=discover_private_key,
        ),
    )


def plan_sdk_tools_install(
    context: ScenarioExecutionContext, tools: tuple[str, ...], catalog: Path | None
) -> tuple[RemoteCommandOperation, ...]:
    """Install what the catalog's prepare.py calls for these SDKs."""
    node = catalog / ".node-version" if catalog else None
    return (
        ansible_operation(
            context=context,
            operation_id="vm.sdk_tools.install",
            summary="Install SDK preparation tools",
            playbook=bundled_ansible_root() / "playbooks" / "install-sdk-tools.yml",
            extra_vars={
                "sdk_tools": ",".join(tools),
                "node_version": (
                    node.read_text().strip() if node and node.is_file() else ""
                ),
                "vm_user": context.vm_request.user,
            },
        ),
    )


def _rsync_operation(
    vm_request: VmRequest,
    *,
    operation_id: str,
    summary: str,
    source: Path,
    destination: str,
    discover_private_key: bool,
) -> RemoteCommandOperation:
    if vm_request.lifecycle == "external":
        if vm_request.host is None:
            raise ValueError("external VM lifecycle requires a host")
        host = vm_request.host
    else:
        host = f"<multipass-ip:{vm_request.name or DEFAULT_NAMESPACE}>"
    return RemoteCommandOperation(
        operation_id=operation_id,
        summary=summary,
        argv=tuple(
            repo_rsync_command(
                source=source,
                user=vm_request.user,
                host=host,
                destination=destination,
                ssh_rsh=ssh_command(
                    private_key_path=find_ssh_private_key_path(find_ssh_public_key())
                    if discover_private_key
                    else None
                ),
            )
        ),
    )


def plan_repo_sync_to_vm(
    context: ScenarioExecutionContext,
    *,
    discover_private_key: bool = True,
) -> tuple[RemoteCommandOperation, ...]:
    """Rsync the repository checkout into the VM."""
    return (
        _rsync_operation(
            context.vm_request,
            operation_id="repo.sync_to_vm",
            summary="Sync repository into VM",
            source=context.repo_root,
            destination=_remote_project_dir(context.vm_request),
            discover_private_key=discover_private_key,
        ),
    )


def plan_assets_sync_to_vm(
    context: ScenarioExecutionContext,
    *,
    discover_private_key: bool = True,
) -> tuple[RemoteCommandOperation, ...]:
    """Rsync the scenario's tooling assets into the VM."""
    if context.assets_root is None:
        raise ValueError("assets sync requires context.assets_root")
    return (
        _rsync_operation(
            context.vm_request,
            operation_id=_ASSETS_SYNC_TO_VM,
            summary="Sync tooling assets into VM",
            source=context.assets_root,
            destination=remote_assets_dir(context.vm_request),
            discover_private_key=discover_private_key,
        ),
    )


def plan_containerd_launcher_sync_to_vm(
    context: ScenarioExecutionContext,
) -> tuple[RemoteCommandOperation, ...]:
    """Stage only the direct launcher, outside both mirrored checkouts."""
    platform = platform_root(context.repo_root)
    if platform is None or platform == context.repo_root:
        return ()
    assets = "deploy/containerd-rootless"
    return (
        _rsync_operation(
            context.vm_request,
            operation_id=_LAUNCHER_SYNC,
            summary="Sync platform launcher into VM",
            source=platform / assets,
            destination=f"{_remote_home(context.vm_request)}/nanolab-platform/{assets}",
            discover_private_key=True,
        ),
    )


def plan_chart_sync_to_vm(
    context: ScenarioExecutionContext,
) -> tuple[RemoteCommandOperation, ...]:
    """Stage the Helm charts of a platform checkout that is not the server's."""
    platform = platform_root(context.repo_root)
    if platform is None or platform == context.repo_root:
        return ()
    return (
        _rsync_operation(
            context.vm_request,
            operation_id=_CHART_SYNC,
            summary="Sync platform chart into VM",
            source=platform / "deploy/helm",
            destination=_remote_chart_dir(context.vm_request),
            discover_private_key=True,
        ),
    )


def plan_containerd_maven_sync_to_vm(
    context: ScenarioExecutionContext,
    *,
    source: Path,
    destination: Path,
) -> tuple[RemoteCommandOperation, ...]:
    """Sync an already filtered repository, including its SHA256 receipt."""
    return (
        _rsync_operation(
            context.vm_request,
            operation_id="containerd.maven.sync_to_vm",
            summary="Sync isolated containerd Maven artifacts",
            source=source,
            destination=str(destination),
            discover_private_key=True,
        ),
    )


def plan_containerd_rootless_install(
    context: ScenarioExecutionContext,
) -> tuple[RemoteCommandOperation, ...]:
    """Install and verify the rootless daemon after NanoLab assets are synced."""
    return (
        ansible_operation(
            context=context,
            operation_id="vm.provision_containerd_rootless",
            summary="Provision rootless containerd",
            playbook=bundled_ansible_root()
            / "playbooks"
            / "provision-containerd-rootless.yml",
            extra_vars={
                "vm_user": context.vm_request.user,
                "vm_home": _remote_home(context.vm_request),
            },
        ),
    )


def _retarget_ansible_argv(
    argv: tuple[str, ...] | list[str],
    *,
    host: str,
    port: int | None,
    private_key: Path | None,
) -> list[str]:
    """Point an Ansible playbook argv at a resolved SSH endpoint."""
    argv = list(argv)
    if "-i" in argv:
        argv[argv.index("-i") + 1] = f"{host},"
    if port is not None:
        argv.extend(["-e", f"ansible_port={port}"])
    if private_key is not None:
        if "--private-key" in argv:
            argv[argv.index("--private-key") + 1] = str(private_key)
        else:
            argv.extend(["--private-key", str(private_key)])
    return argv


def retarget_bootstrap_operation(
    operation: RemoteCommandOperation,
    *,
    context: ScenarioExecutionContext,
    host: str,
    port: int | None = None,
    private_key: Path | None = None,
) -> RemoteCommandOperation:
    """Point an Ansible or repository-sync operation at a resolved SSH endpoint."""
    if operation.argv and operation.argv[0] == "ansible-playbook":
        return cast(
            RemoteCommandOperation,
            replace(
                operation,
                argv=tuple(
                    _retarget_ansible_argv(
                        operation.argv, host=host, port=port, private_key=private_key
                    )
                ),
            ),
        )

    if operation.operation_id in (
        "repo.sync_to_vm",
        _ASSETS_SYNC_TO_VM,
        _LAUNCHER_SYNC,
        _CHART_SYNC,
        "containerd.maven.sync_to_vm",
    ):
        request = context.vm_request
        assets = operation.operation_id == _ASSETS_SYNC_TO_VM
        preserve_paths = operation.operation_id in {
            _LAUNCHER_SYNC,
            _CHART_SYNC,
            "containerd.maven.sync_to_vm",
        }
        if assets and context.assets_root is None:
            raise ValueError("assets sync requires context.assets_root")
        destination = (
            operation.argv[-1].rpartition(":")[2]
            if preserve_paths
            else remote_assets_dir(request)
            if assets
            else _remote_project_dir(request)
        )
        if not destination:
            raise ValueError("Sync destination is missing")
        argv = repo_rsync_command(
            source=Path(operation.argv[-2])
            if preserve_paths
            else (cast(Path, context.assets_root) if assets else context.repo_root),
            user=request.user,
            host=host,
            destination=destination,
            ssh_rsh=ssh_command(private_key_path=private_key, port=port),
        )
        return cast(RemoteCommandOperation, replace(operation, argv=tuple(argv)))

    return operation


def plan_registry_ensure_container(
    context: ScenarioExecutionContext,
    *,
    discover_private_key: bool = True,
) -> tuple[RemoteCommandOperation, ...]:
    """Ensure the local registry container is running on the VM."""
    registry_host, registry_port = context.local_registry.rsplit(":", 1)
    return (
        ansible_operation(
            context=context,
            operation_id="registry.ensure_container",
            summary="Ensure local registry container is running",
            playbook=bundled_ansible_root() / "playbooks" / "ensure-registry.yml",
            extra_vars={
                "registry": context.local_registry,
                "registry_host": registry_host,
                "registry_port": registry_port,
                "registry_container_name": REGISTRY_CONTAINER_NAME,
            },
            discover_private_key=discover_private_key,
        ),
    )


def plan_k3s_install(
    context: ScenarioExecutionContext,
    *,
    discover_private_key: bool = True,
) -> tuple[RemoteCommandOperation, ...]:
    """Install k3s and write the VM's kubeconfig."""
    vm_request = context.vm_request
    return (
        ansible_operation(
            context=context,
            operation_id="k3s.install",
            summary="Install k3s",
            playbook=bundled_ansible_root() / "playbooks" / "provision-k3s.yml",
            extra_vars={
                "vm_user": vm_request.user,
                "kubeconfig_path": _kubeconfig_path(vm_request),
                "hpa_scale_to_zero": str(vm_request.hpa_scale_to_zero).lower(),
            },
            discover_private_key=discover_private_key,
        ),
    )


def plan_k3s_configure_registry(
    context: ScenarioExecutionContext,
    *,
    discover_private_key: bool = True,
) -> tuple[RemoteCommandOperation, ...]:
    """Point k3s at the local registry so it can pull the images it is given."""
    registry_host, registry_port = context.local_registry.rsplit(":", 1)
    return (
        ansible_operation(
            context=context,
            operation_id="k3s.configure_registry",
            summary="Configure k3s registry access",
            playbook=bundled_ansible_root()
            / "playbooks"
            / "configure-k3s-registry.yml",
            extra_vars={
                "registry": context.local_registry,
                "registry_host": registry_host,
                "registry_port": registry_port,
            },
            discover_private_key=discover_private_key,
        ),
    )


def plan_loadtest_install_k6(
    context: ScenarioExecutionContext,
) -> tuple[RemoteCommandOperation, ...]:
    """Install k6 on the VM for the load tests."""
    return (
        ansible_operation(
            context=context,
            operation_id="loadtest.install_k6",
            summary="Install k6 for load testing",
            playbook=bundled_ansible_root() / "playbooks" / "install-k6.yml",
            extra_vars={},
        ),
    )
