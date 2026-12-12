"""A run's Kubernetes commands stay on the kubeconfig its target captured."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sonata_tasks.execution.models import CommandOptions, CommandTaskSpec, TaskResult
from sonata_tasks.minikube import MinikubeTarget

from nanolab.plans import cli_recipe, validate
from nanolab.tasks import kubectl
from nanolab.tasks.kubectl import (
    PinnedKubeconfigExecutor,
    k8s_deployment_readiness,
    k8s_function_resources_absent,
)
from nanolab.tasks.recipes.kubernetes import kubernetes_api_endpoint_resource
from nanolab.tasks.resource_tasks import acquire_now, release_now, resource_of


class Recording:
    def __init__(self) -> None:
        self.specs: list[CommandTaskSpec] = []

    def binding_key(self, role: str) -> str:
        return role

    def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
        self.specs.append(task)
        return TaskResult(task_id="t", status="passed", return_code=0)


def test_shell_probes_read_the_captured_kubeconfig(tmp_path: Path) -> None:
    """Readiness and absence poll kubectl through bash, which the pin missed."""
    delegate = Recording()
    pinned = PinnedKubeconfigExecutor(cast(Any, delegate), tmp_path / "kubeconfig")
    probes = (
        *k8s_deployment_readiness(
            deployment="fn-a", namespace="ns", executor=pinned, role="host"
        ),
        k8s_function_resources_absent(
            function="a", namespace="ns", executor=pinned, role="host"
        ),
    )
    for probe in probes:
        pinned.run(
            CommandTaskSpec(
                task_id=probe.title,
                summary=probe.title,
                argv=cast(tuple[str, ...], probe.argv),
                options=probe.options or CommandOptions(),
            )
        )
    assert [spec.argv[0] for spec in delegate.specs] == ["bash", "kubectl", "bash"]
    assert {spec.options.env["KUBECONFIG"] for spec in delegate.specs} == {
        str(tmp_path / "kubeconfig")
    }


def test_both_recipe_plans_pin_with_the_shell_aware_executor() -> None:
    assert validate.PinnedKubeconfigExecutor is PinnedKubeconfigExecutor
    assert cli_recipe.PinnedKubeconfigExecutor is PinnedKubeconfigExecutor


def test_the_api_forward_keeps_its_cluster_across_an_ambient_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same context alias in another kubeconfig must not move the forward."""
    launched: list[tuple[str, ...]] = []

    class Forward:
        def __init__(self, argv: tuple[str, ...], **_kwargs: object) -> None:
            launched.append(argv)
            self.stdout = io.StringIO("Forwarding from 127.0.0.1:40001 -> 8080\n")

        def poll(self) -> None:
            return None

        def terminate(self) -> None: ...

        def wait(self, timeout: float) -> int:
            return 0

    monkeypatch.setattr(kubectl.subprocess, "Popen", Forward)
    monkeypatch.setattr(kubectl.select, "select", lambda read, *_args: (read, [], []))
    captured = tmp_path / "selected-kubeconfig.json"
    target = resource_of(
        "Target",
        lambda _inputs: MinikubeTarget(profile="p", context="minikube", nodes=("p",)),
        lambda _inputs, _value: None,
    )
    release = resource_of("Release", lambda _i: "r", lambda _i, _v: None)
    forward = kubernetes_api_endpoint_resource(
        release=release,
        namespace="ns",
        target=target,
        executor=cast(Any, None),
        run_dir=tmp_path,
        kubeconfig=captured,
    )
    inputs = cast(
        Any,
        SimpleNamespace(
            resource=lambda r: (
                MinikubeTarget(profile="p", context="minikube", nodes=("p",))
                if r is target
                else "r"
            )
        ),
    )
    for ambient in ("first", "second"):
        monkeypatch.setenv("KUBECONFIG", str(tmp_path / ambient))
        assert acquire_now(forward, inputs) == "http://127.0.0.1:40001"
        release_now(forward, inputs, "http://127.0.0.1:40001")
    assert len(launched) == 2
    for argv in launched:
        assert argv[:5] == (
            "kubectl",
            "--kubeconfig",
            str(captured),
            "--context",
            "minikube",
        )
