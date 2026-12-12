"""Kubernetes task helpers shared with sonata, plus nanolab's own waits."""

from __future__ import annotations

import re
import select
import shlex
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from sonata_engine import Resource, TaskInputs
from sonata_tasks.command import CommandTask
from sonata_tasks.execution.models import CommandOptions, CommandTaskSpec, TaskResult
from sonata_tasks.execution.ports import CommandTaskExecutor
from sonata_tasks.kubectl import (
    ClusterIpEndpointTask,
    KubectlTask,
    k8s_deployment_readiness,
)
from sonata_tasks.kubectl import (
    PinnedKubeconfigExecutor as _KubectlPinnedExecutor,
)

from nanolab.tasks.resource_tasks import resource_of


class PinnedKubeconfigExecutor(_KubectlPinnedExecutor):
    """Pin every command, so kubectl inside a shell probe reads the captured file.

    Sonata's pin covers argv[0] kubectl and helm only; readiness and absence
    poll kubectl through bash and read the ambient kubeconfig instead.
    """

    def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
        """Inject KUBECONFIG into every command, then delegate execution."""
        task = replace(
            task,
            options=replace(
                task.options,
                env={**task.options.env, "KUBECONFIG": str(self.kubeconfig)},
            ),
        )
        return self.delegate.run(task, dry_run=dry_run)


def pinned_port_forward_resource(
    *,
    namespace: str,
    resource: str,
    remote_port: int,
    log_path: Path,
    kubeconfig: Path,
    context: Any,
    requires: tuple[Resource[Any], ...] = (),
) -> Resource[str]:
    """Forward one service through the captured kubeconfig, not the ambient one.

    Sonata's port-forward spawns kubectl with the operator's environment, so a
    kubeconfig switched since capture, with the same context alias, moves it.
    """
    # ponytail: Sonata's kubectl_port_forward_resource plus --kubeconfig; fold
    # back once Sonata's takes a kubeconfig.
    process: subprocess.Popen[str] | None = None

    def stop() -> None:
        nonlocal process
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()
        process = None

    def acquire(inputs: TaskInputs) -> str:
        nonlocal process
        log_path.parent.mkdir(parents=True, exist_ok=True)
        process = subprocess.Popen(
            (
                "kubectl",
                "--kubeconfig",
                str(kubeconfig),
                "--context",
                context(inputs),
                "-n",
                namespace,
                "port-forward",
                "--address",
                "127.0.0.1",
                resource,
                f"0:{remote_port}",
            ),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        stream = process.stdout
        if stream is None:
            stop()
            raise RuntimeError("Kubernetes port-forward has no output stream")
        deadline = time.monotonic() + 30
        try:
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(
                        "Kubernetes port-forward exited before readiness"
                    )
                readable, _, _ = select.select([stream], [], [], 0.2)
                if not readable:
                    continue
                line = stream.readline()
                if not line:
                    raise RuntimeError("Kubernetes port-forward closed its output")
                with log_path.open("a") as log:
                    log.write(line)
                match = re.search(
                    rf"Forwarding from 127\.0\.0\.1:(\d+) -> {remote_port}\b", line
                )
                if match:
                    return f"http://127.0.0.1:{match.group(1)}"
            raise RuntimeError("Kubernetes port-forward did not become ready")
        except BaseException:
            stop()
            raise

    return resource_of(
        f"Forward {resource} from namespace {namespace}",
        acquire,
        lambda _inputs, _value: stop(),
        requires=requires,
        always_release=True,
    )


def k8s_function_resources_absent(
    *,
    function: str,
    namespace: str,
    executor: CommandTaskExecutor,
    role: str,
    timeout_seconds: int = 120,
    cwd: Path | None = None,
) -> CommandTask:
    """Wait for a function's Deployment and Service to disappear from `namespace`.

    Polls `kubectl get` every two seconds until both objects are gone or
    `timeout_seconds` elapses, in which case the task fails with a message naming
    the function and the budget it exhausted. Used after a deregistration to
    confirm the control plane really released the pods. Only NotFound is treated
    as absence; other kubectl failures preserve their diagnostics and exit code.
    """
    attempts = max(1, timeout_seconds // 2)
    resources = (f"deployment/fn-{function}", f"service/fn-{function}")
    checks = " ".join(
        f"if object=$(kubectl -n {shlex.quote(namespace)} get "
        f"{shlex.quote(resource)} --ignore-not-found -o name); then "
        '[ -n "$object" ] && present=1; else exit $?; fi;'
        for resource in resources
    )
    missing = (
        f"function {function} resources did not disappear within {timeout_seconds}s"
    )
    script = (
        f"for _ in $(seq 1 {attempts}); do present=0; {checks} "
        '[ "$present" -eq 0 ] && exit 0; sleep 2; done; '
        f"echo {shlex.quote(missing)} >&2; "
        "exit 1"
    )
    return CommandTask(
        title=f"Wait for {function} resources to disappear",
        argv=("bash", "-lc", script),
        executor=executor,
        role=role,
        options=CommandOptions(cwd=cwd),
    )


__all__ = [
    "ClusterIpEndpointTask",
    "KubectlTask",
    "PinnedKubeconfigExecutor",
    "k8s_deployment_readiness",
    "k8s_function_resources_absent",
    "pinned_port_forward_resource",
]
