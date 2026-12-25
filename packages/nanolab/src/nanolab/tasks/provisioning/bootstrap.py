"""Bootstrap operations: run remote command plans against a provisioned VM."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from sonata_engine.workflow.reporting import subtask
from sonata_tasks.execution.models import CommandOptions
from sonata_tasks.execution.ports import CommandTaskExecutor
from sonata_tasks.shell import SubprocessShell
from sonata_tasks.tasks.executors import (
    HostCommandRunner,
    HostCommandTaskExecutor,
    VmCommandResult,
    VmCommandTaskExecutor,
)
from sonata_tasks.tasks.models import CommandTaskSpec, TaskResult
from sonata_tasks.vm.azure import AzureVmProvider
from sonata_tasks.vm.proxmox import ProxmoxVmProvider

from nanolab.core.deployment import LOCAL_REGISTRY
from nanolab.tasks.components.bootstrap import retarget_bootstrap_operation
from nanolab.tasks.components.context import ScenarioExecutionContext
from nanolab.tasks.components.operations import (
    RemoteCommandOperation,
    ScenarioOperation,
)
from nanolab.tasks.infra.ansible import OWN_STDIN
from nanolab.tasks.vm.models import VmRequest


def scenario_context(
    repo_root: Path,
    request: VmRequest,
    assets_root: Path,
) -> ScenarioExecutionContext:
    """Build the execution context the bootstrap planners expect for `request`."""
    return ScenarioExecutionContext(
        repo_root=repo_root,
        scenario_name="provision",
        runtime="java",
        namespace=None,
        local_registry=LOCAL_REGISTRY,
        resolved_scenario=None,
        vm_request=request,
        cleanup_vm=False,
        assets_root=assets_root,
    )


@dataclass
class OperationTask:
    """Runs one RemoteCommandOperation through an executor, raising on failure."""

    task_id: str
    title: str
    spec: CommandTaskSpec
    executor: CommandTaskExecutor

    def run(self) -> TaskResult:
        """Run the operation and raise with its output if it did not pass."""
        result = self.executor.run(self.spec)
        if result.status != "passed":
            detail = (
                "\n".join(
                    part
                    for part in (result.stdout.strip(), result.stderr.strip())
                    if part
                )
                or "no output"
            )
            raise RuntimeError(
                f"{self.task_id} failed (exit {result.return_code}): {detail}"
            )
        return result


def operation_task(
    operation: RemoteCommandOperation,
    executor: CommandTaskExecutor,
    *,
    title: str | None = None,
) -> OperationTask:
    """Wrap `operation` as a runnable task for a host executor."""
    argv = tuple(operation.argv)
    if operation.execution_target == "host":
        argv = (*OWN_STDIN, *argv)
    spec = CommandTaskSpec(
        task_id=operation.operation_id,
        summary=operation.summary,
        argv=argv,
        role="stack" if operation.execution_target == "vm" else "host",
        options=CommandOptions(env=dict(operation.env), remote_dir=None),
    )
    return OperationTask(
        task_id=spec.task_id,
        title=title if title is not None else spec.summary,
        spec=spec,
        executor=executor,
    )


class ProviderRunner:
    """A VM provider as a VmCommandRunner, carrying the role's defaults.

    Calls the provider directly: the adapter that used to sit in between did
    nothing but rename a keyword, one layer below the one that supplies the
    defaults.
    """

    def __init__(
        self,
        provider: object,
        request: object,
        *,
        default_env: dict[str, str] | None = None,
        default_dir: str | None = None,
    ) -> None:
        """Keep the machine and what a command may leave out."""
        self._provider = provider
        self._request = request
        self._default_env = default_env or {}
        self._default_dir = default_dir

    def run_vm_command(
        self,
        argv: tuple[str, ...],
        *,
        env: dict[str, str],
        remote_dir: str | None,
        dry_run: bool,
    ) -> VmCommandResult:
        """Run `argv` in the machine, filling in the default directory and env."""
        merged = {**self._default_env, **env}
        return cast(
            VmCommandResult,
            self._provider.exec_argv(  # type: ignore[attr-defined]
                self._request,
                argv,
                env=merged or None,
                remote_dir=remote_dir or self._default_dir,
                dry_run=dry_run,
            ),
        )


def run_bootstrap_operations(
    provider: object,
    operations: Iterable[RemoteCommandOperation],
    *,
    role: str,
    request: VmRequest | None = None,
) -> None:
    """Run the planned operations in order.

    An operation that asks for the VM runs inside `request`'s machine, and is
    refused when the caller names none.
    """
    runner = cast(
        HostCommandRunner, getattr(provider, "shell", None) or SubprocessShell()
    )
    # Materialised because it is inspected before it is run, and a generator
    # would arrive at the loop already spent.
    planned = tuple(operations)
    # Without a request an operation that asks for the VM has no way to get there,
    # so say so before anything runs rather than running it locally.
    inside_vm = [
        operation.operation_id
        for operation in planned
        if operation.execution_target == "vm"
    ]
    if inside_vm and request is None:
        raise ValueError(
            "bootstrap runs on the host, but these operations ask for the VM: "
            + ", ".join(inside_vm)
        )
    host = HostCommandTaskExecutor(runner)
    vm = VmCommandTaskExecutor(ProviderRunner(provider, request), target_key=role)
    tasks: list[OperationTask] = [
        operation_task(
            cast(
                RemoteCommandOperation,
                replace(
                    operation, operation_id=f"provision.{role}.{operation.operation_id}"
                ),
            ),
            vm if operation.execution_target == "vm" else host,
        )
        for operation in planned
    ]
    for task in tasks:
        with subtask(task_id=task.task_id, title=task.title):
            task.run()


def remote_operations(
    operations: Iterable[ScenarioOperation],
) -> tuple[RemoteCommandOperation, ...]:
    """Narrow scenario operations to the remote commands bootstrap can run."""
    resolved: list[RemoteCommandOperation] = []
    for operation in operations:
        if not isinstance(operation, RemoteCommandOperation):
            raise TypeError(f"bootstrap operation is not a remote command: {operation}")
        resolved.append(operation)
    return tuple(resolved)


def retarget_cloud_operations(
    orchestrator: object,
    context: ScenarioExecutionContext,
    operations: Iterable[RemoteCommandOperation],
) -> tuple[RemoteCommandOperation, ...]:
    """Re-point the operations at the host the provider resolved after ensure."""
    request = context.vm_request
    if not isinstance(orchestrator, (AzureVmProvider, ProxmoxVmProvider)):
        # Multipass plans are built against the synthetic "{name}.internal"
        # host; re-point them at the post-ensure connection host (for external
        # the planner already used the configured host, so this is identity).
        # When resolution still yields the placeholder there is no real host
        # to substitute, and operations the shim retargeted pre-ensure via
        # cloud endpoint helpers must not be overwritten.
        if request.host is None or request.host == f"{request.name}.internal":
            return tuple(operations)
        return tuple(
            retarget_bootstrap_operation(
                operation,
                context=context,
                host=request.host,
                port=None,
                private_key=None,
            )
            for operation in operations
        )

    if isinstance(orchestrator, ProxmoxVmProvider):
        host, port = orchestrator.ssh_endpoint(request)
    else:
        host, port = orchestrator.connection_host(request), None
    private_key = orchestrator.ssh_private_key_path(request)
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
