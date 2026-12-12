"""VM resources for provisioning: acquire, verify, release per role."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from proxmox_vm_sdk.exceptions import VmNotFoundError as ProxmoxVmNotFoundError
from sonata_engine import Resource, TaskInputs
from sonata_tasks.vm import vm_resource
from sonata_tasks.vm.adapters import VmLifecycleAdapter
from sonata_tasks.vm.azure import AzureVmProvider
from sonata_tasks.vm.ports import VmOrchestratorProtocol
from sonata_tasks.vm.proxmox import ProxmoxVmProvider

from nanolab.tasks.resource_tasks import call, release_call
from nanolab.tasks.vm.models import VmConfig, VmInfo, VmRequest, vm_remote_home


def vm_exists(provider: object, request: VmRequest) -> bool:
    """Ask the provider whether a machine already holds this request's name.

    Only the provider's own authority counts: a probe that cannot answer
    raises rather than guessing, because a wrong "absent" lets a run adopt and
    then destroy a machine it never created.
    """
    probe = getattr(provider, "vm_exists", None)
    if callable(probe):
        exists = probe(request)
    elif isinstance(provider, AzureVmProvider):
        # The Azure provider already probes the remote authority before ensure.
        exists = provider._exists_in_azure(request)  # noqa: SLF001 - SDK authority probe
    elif isinstance(provider, ProxmoxVmProvider):
        try:
            provider._client(request).get_vm(request.name or "").info()  # noqa: SLF001 - SDK lookup
        except ProxmoxVmNotFoundError:
            exists = False
        else:
            exists = True
    else:
        raise RuntimeError("VM provider cannot establish ownership before provisioning")
    if type(exists) is not bool:
        raise RuntimeError("VM ownership probe must return a boolean")
    return exists


class VmAdoptionRefusedError(RuntimeError):
    """A VM already holds the name: this run did not create it and will not own it."""


class VerifiedLifecycle:
    """VmLifecycleProtocol wrapper that runs a verifier after each acquire."""

    def __init__(
        self,
        lifecycle: VmLifecycleAdapter,
        after_ensure: Callable[[VmInfo], None],
    ) -> None:
        """Wrap `lifecycle`, calling `after_ensure` with each ensured VM's info."""
        self._lifecycle = lifecycle
        self._after_ensure = after_ensure

    def ensure_running(self, config: VmConfig) -> VmInfo:
        """Ensure the VM matches `config`, verify it, and return its info."""
        info = self._lifecycle.ensure_running(config)
        self._after_ensure(info)
        return info

    def destroy(self, info: VmInfo) -> None:
        """Tear down the VM described by `info`."""
        self._lifecycle.destroy(info)


def provisioned_vm(
    *,
    title: str,
    request: VmRequest,
    provider: object,
    after_ensure: Callable[[VmInfo], None] | None = None,
    requires: tuple[Resource[Any], ...] = (),
    external: bool = False,
    ledger: Path | None = None,
) -> Resource[VmInfo]:
    """Build a Sonata VM resource that launches, verifies, and destroys its own VM.

    A managed VM whose name is already taken is refused before ensure: Sonata's
    resource adopts whatever holds the name, and its release and its failed
    acquire's compensation both destroy it. Refused here, nothing is launched
    and nothing destroyed. Once the name was free, a VM the ensure leaves
    behind is this run's, so a partial launch is still compensated.

    Sonata re-runs a passed acquire on resume, when the VM it launched is still
    there. A workflow that resumes passes `ledger`, a directory of its run: a
    marker named after the VM is written before the launch and removed after
    the destroy, and a VM with a marker is this run's own and is adopted.
    Without a ledger, a VM left by an earlier run is refused like any other.
    """
    config = VmConfig(
        name=request.name or request.host or title,
        cpus=request.cpus,
        memory=request.memory,
        disk=request.disk,
    )
    lifecycle = VerifiedLifecycle(
        VmLifecycleAdapter(
            cast(VmOrchestratorProtocol, provider),
            lifecycle=request.lifecycle,
            credentials=request,
        ),
        after_ensure or (lambda _info: None),
    )
    resource = vm_resource(
        title=title,
        lifecycle=lifecycle,  # type: ignore[arg-type]
        config=config,
        fallback_info=VmInfo(
            name=config.name,
            host=request.host or "",
            user=request.user,
            home=vm_remote_home(request),
        ),
        external=external,
    )
    if external or request.lifecycle == "external":
        return replace(resource, requires=requires)
    launch, destroy = resource.acquire, resource.release
    marker = ledger / config.name if ledger is not None else None

    def acquire(inputs: TaskInputs) -> VmInfo:
        owned = marker is not None and marker.is_file()
        if not owned and vm_exists(provider, request):
            raise VmAdoptionRefusedError(f"refusing to adopt existing VM {config.name}")
        if marker is not None:
            # ponytail: a launch that fails and is compensated leaves the
            # marker; it only ever adopts a VM of this name for this run.
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
        return cast(VmInfo, launch.run(inputs).value)

    def release(inputs: TaskInputs, _info: VmInfo) -> None:
        _ = destroy.run(inputs)
        if marker is not None:
            marker.unlink(missing_ok=True)

    return replace(
        resource,
        acquire=call(title, acquire),
        release=release_call(resource.release_title, release),
        requires=requires,
    )
