from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from sonata_engine import TaskInputs
from sonata_tasks.vm.adapters import VmLifecycleAdapter
from sonata_tasks.vm.models import VmRequest as SharedVmRequest

from nanolab.tasks.provisioning.resources import (
    VerifiedLifecycle,
    VmAdoptionRefusedError,
    provisioned_vm,
)
from nanolab.tasks.resource_tasks import acquire_now, release_now
from nanolab.tasks.vm.models import VmConfig, VmInfo, VmRequest


@dataclass
class FakeProvider:
    ensured: list[VmConfig] = None  # type: ignore[assignment]
    destroyed: list[VmInfo] = None  # type: ignore[assignment]
    existing: bool = False

    def __post_init__(self) -> None:
        self.ensured: list[VmConfig] = []
        self.destroyed: list[VmInfo] = []

    def vm_exists(self, request: SharedVmRequest) -> bool:
        return self.existing

    def ensure_running(self, request: SharedVmRequest) -> _Result:
        self.ensured.append(
            VmConfig(
                name=request.name or "x",
                cpus=request.cpus,
                memory=request.memory,
                disk=request.disk,
            )
        )
        return _Result(return_code=0)

    def connection_host(self, request: SharedVmRequest) -> str:
        return "10.0.0.5"

    def teardown(self, request: SharedVmRequest) -> _Result:
        self.destroyed.append(
            VmInfo(
                name=request.name or "x",
                host="10.0.0.5",
                user="ubuntu",
                home="/home/ubuntu",
            )
        )
        return _Result(return_code=0)


@dataclass
class _Result:
    return_code: int
    stdout: str = ""
    stderr: str = ""


def test_verified_lifecycle_runs_verifier_after_ensure() -> None:
    calls: list[VmInfo] = []
    lifecycle = VerifiedLifecycle(
        VmLifecycleAdapter(FakeProvider(), lifecycle="multipass"),
        calls.append,
    )
    info = lifecycle.ensure_running(VmConfig(name="stack"))
    assert calls == [info]


def test_provisioned_vm_builds_resource_with_fallback_info() -> None:
    request = VmRequest(lifecycle="multipass", name="stack", host="10.0.0.5")
    resource = provisioned_vm(title="stack", request=request, provider=FakeProvider())
    assert resource.title == "stack"


REQUEST = VmRequest(lifecycle="multipass", name="stack")


def test_an_existing_vm_is_refused_and_left_alone() -> None:
    """A VM already holding the name is the operator's, or a kept run's.

    Adopting it would make release (or a failed acquire's compensation)
    destroy a machine this run never created.
    """
    provider = FakeProvider(existing=True)
    resource = provisioned_vm(title="stack", request=REQUEST, provider=provider)

    with pytest.raises(VmAdoptionRefusedError, match="refusing to adopt"):
        acquire_now(resource, TaskInputs.empty())

    assert provider.ensured == []
    assert provider.destroyed == []


def test_a_vm_this_run_launched_is_destroyed_on_release() -> None:
    provider = FakeProvider()
    resource = provisioned_vm(title="stack", request=REQUEST, provider=provider)

    info = acquire_now(resource, TaskInputs.empty())
    release_now(resource, TaskInputs.empty(), info)

    assert [config.name for config in provider.ensured] == ["stack"]
    assert [vm.name for vm in provider.destroyed] == ["stack"]


def test_a_partial_launch_is_destroyed_because_the_name_was_free() -> None:
    provider = FakeProvider()

    def fail(_info: VmInfo) -> None:
        raise RuntimeError("bootstrap failed")

    resource = provisioned_vm(
        title="stack", request=REQUEST, provider=provider, after_ensure=fail
    )

    with pytest.raises(RuntimeError, match="bootstrap failed"):
        acquire_now(resource, TaskInputs.empty())

    assert [vm.name for vm in provider.destroyed] == ["stack"]


def test_an_external_vm_is_neither_probed_nor_destroyed() -> None:
    provider = FakeProvider(existing=True)
    request = VmRequest(lifecycle="external", name="stack", host="10.0.0.5")
    resource = provisioned_vm(
        title="stack", request=request, provider=provider, external=True
    )

    info = acquire_now(resource, TaskInputs.empty())
    release_now(resource, TaskInputs.empty(), info)

    assert provider.destroyed == []


def test_a_ledger_records_ownership_before_the_launch(tmp_path: Path) -> None:
    """A crash between launch and the journal's record must still leave proof."""
    provider = FakeProvider()
    ledger = tmp_path / "owned-vms"
    seen: list[bool] = []
    original = provider.ensure_running

    def ensure_running(request: SharedVmRequest) -> _Result:
        seen.append((ledger / "stack").is_file())
        return original(request)

    provider.ensure_running = ensure_running  # type: ignore[method-assign]
    resource = provisioned_vm(
        title="stack", request=REQUEST, provider=provider, ledger=ledger
    )

    info = acquire_now(resource, TaskInputs.empty())

    assert seen == [True]
    release_now(resource, TaskInputs.empty(), info)
    assert not (ledger / "stack").exists()


def test_a_resumed_run_adopts_the_vm_its_ledger_owns(tmp_path: Path) -> None:
    """Sonata re-runs a passed acquire on resume: the VM is this run's own."""
    provider = FakeProvider(existing=True)
    ledger = tmp_path / "owned-vms"
    ledger.mkdir()
    (ledger / "stack").touch()
    resource = provisioned_vm(
        title="stack", request=REQUEST, provider=provider, ledger=ledger
    )

    info = acquire_now(resource, TaskInputs.empty())
    release_now(resource, TaskInputs.empty(), info)

    assert [vm.name for vm in provider.destroyed] == ["stack"]


def test_a_ledger_without_the_vm_still_refuses_it(tmp_path: Path) -> None:
    provider = FakeProvider(existing=True)
    resource = provisioned_vm(
        title="stack",
        request=REQUEST,
        provider=provider,
        ledger=tmp_path / "owned-vms",
    )

    with pytest.raises(VmAdoptionRefusedError):
        acquire_now(resource, TaskInputs.empty())

    assert provider.destroyed == []
