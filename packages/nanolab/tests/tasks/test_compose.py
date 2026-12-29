import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import override

import pytest
from sonata_engine import Resource, Task, TaskInputs, TaskOutcome, Workflow
from sonata_tasks.execution.models import CommandTaskSpec, TaskResult

from nanolab.tasks.compose import (
    ComposeEndpointsBusyError,
    DockerComposeProject,
    compose_endpoints_lock,
    isolated_compose_resource,
    local_registry,
    platform_compose_project,
)
from nanolab.tasks.resource_tasks import acquire_now, release_now, resource_of


@dataclass
class RecordingExecutor:
    seen: list[CommandTaskSpec] = field(default_factory=list)
    fail_readiness: bool = False

    def binding_key(self, role: str) -> str:
        return f"test:{role}"

    def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
        self.seen.append(task)
        failed = self.fail_readiness and task.argv[0] == "curl"
        return TaskResult(
            task_id=task.task_id,
            status="failed" if failed else "passed",
            return_code=7 if failed else 0,
            stderr="not ready" if failed else "",
        )


@pytest.mark.parametrize("fail_readiness", [False, True])
def test_isolated_compose_keeps_consumer_policy_value_and_dependency_lifecycle(
    tmp_path: Path, fail_readiness: bool
) -> None:
    executor = RecordingExecutor(fail_readiness=fail_readiness)
    project = DockerComposeProject(
        "experiment",
        Path("compose.yaml"),
        "http://ready",
        build=False,
        role="stack",
        env={"IMAGE": "application:trial"},
    )
    events: list[str] = []
    dependency = resource_of(
        "Prepare",
        lambda _inputs: events.append("prepare"),
        lambda _inputs, _value: events.append("release"),
    )
    resource = isolated_compose_resource(
        project,
        executor=executor,
        cwd=tmp_path,
        requires=(dependency,),
        endpoints=None,
    )

    class UseProject(Task[None]):
        title = "Use project"

        @override
        def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
            assert inputs.resource(resource) is project
            assert inputs.resource(resource).role == "stack"
            events.append("use")
            return TaskOutcome(value=None)

    workflow = Workflow("experiment")
    workflow.add(UseProject(), requires=(resource,))
    if fail_readiness:
        with pytest.raises(RuntimeError, match="not ready"):
            workflow.run()
        assert events == ["prepare", "release"]
    else:
        workflow.run()
        assert events == ["prepare", "use", "release"]
    assert [
        "curl" if task.argv[0] == "curl" else task.argv[6] for task in executor.seen
    ] == ["down", "up", "curl", "down"]
    assert executor.seen[0].argv == executor.seen[-1].argv
    assert executor.seen[0].argv[-2:] == ("--volumes", "--remove-orphans")
    assert "--build" not in executor.seen[1].argv
    assert all(
        task.role == "stack"
        and task.options.cwd == tmp_path
        and task.options.env == project.env
        for task in executor.seen
    )


@pytest.fixture
def platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a platform checkout, which has no control plane to build."""
    for name in ("JAVA_ROOT", "PLATFORM_ROOT", "CONTROL_PLANE_IMAGE"):
        monkeypatch.delenv(f"NANOFAAS_{name}", raising=False)
    root = tmp_path.resolve() / "platform"
    root.mkdir()
    (root / "bom.yaml").touch()
    return root


def test_a_platform_checkout_builds_the_control_plane_of_the_java_one(
    platform: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    java = tmp_path.resolve() / "java"
    monkeypatch.setenv("NANOFAAS_JAVA_ROOT", str(java))

    project = platform_compose_project("run", platform, env={})

    assert project.build
    assert project.env["NANOFAAS_JAVA_ROOT"] == str(java)
    assert project.env["NANOFAAS_PLATFORM_COMPOSE"] == str(
        platform / "deploy/compose/compose.yaml"
    )


def test_a_platform_checkout_runs_the_image_the_operator_names(
    platform: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NANOFAAS_CONTROL_PLANE_IMAGE", "registry/control-plane:mine")

    project = platform_compose_project("run", platform, env={})

    assert not project.build
    assert project.file == platform / "deploy/compose/compose.yaml"
    assert project.env["NANOFAAS_CONTROL_PLANE_IMAGE"] == "registry/control-plane:mine"


def test_a_platform_checkout_alone_is_refused_before_anything_runs(
    platform: Path,
) -> None:
    with pytest.raises(ValueError, match="NANOFAAS_JAVA_ROOT"):
        _ = platform_compose_project("run", platform, env={})


def _project(
    name: str = "nanofaas-validate", role: str = "host"
) -> DockerComposeProject:
    return DockerComposeProject(name, Path("compose.yaml"), "http://ready", role=role)


class Use(Task[None]):
    title = "Use project"

    @override
    def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
        return TaskOutcome(value=None)


def _locked(
    project: DockerComposeProject, executor: RecordingExecutor
) -> Resource[DockerComposeProject]:
    return isolated_compose_resource(
        project,
        executor=executor,
        endpoints=compose_endpoints_lock(executor=executor, role=project.role),
    )


def _run(resource: Resource[DockerComposeProject]) -> None:
    workflow = Workflow("experiment")
    workflow.add(Use(), requires=(resource,))
    workflow.run()


def test_a_second_run_on_the_same_host_is_refused_before_any_cleanup() -> None:
    """The compose file fixes 8080, 8081 and 9090: two runs cannot share them.

    Without the lock the second run's pre-clean took the first one's project
    down, volumes included.
    """
    executor = RecordingExecutor()
    held = compose_endpoints_lock(executor=executor, role="host")
    value = acquire_now(held, TaskInputs.empty())
    second = RecordingExecutor()

    with pytest.raises(ComposeEndpointsBusyError):
        _run(_locked(_project("nanofaas-recovery"), second))

    assert second.seen == []
    release_now(held, TaskInputs.empty(), value)
    _run(_locked(_project(), second))


def test_the_endpoints_are_given_back_after_a_failed_acquire() -> None:
    failing = RecordingExecutor(fail_readiness=True)
    with pytest.raises(RuntimeError, match="not ready"):
        _run(_locked(_project(), failing))

    _run(_locked(_project(), RecordingExecutor()))


def test_runs_on_different_targets_do_not_contend() -> None:
    executor = RecordingExecutor()
    remote = compose_endpoints_lock(executor=executor, role="stack")
    value = acquire_now(remote, TaskInputs.empty())

    _run(_locked(_project(), executor))

    release_now(remote, TaskInputs.empty(), value)


def test_endpoints_a_run_never_released_are_refused(tmp_path: Path) -> None:
    """A kept or interrupted run's project outlives its process and its flock.

    The next run's pre-clean would take it down, volumes included: it is the
    operator's to inspect and remove.
    """
    script = """
from sonata_engine import TaskInputs
from nanolab.tasks.compose import compose_endpoints_lock
from nanolab.tasks.resource_tasks import acquire_now

class Executor:
    def binding_key(self, role):
        return f"test:{role}"

lock = compose_endpoints_lock(executor=Executor(), role="host")
acquire_now(lock, TaskInputs.empty())
"""
    locks = tmp_path / "locks"
    locks.mkdir()
    _ = subprocess.run(
        (sys.executable, "-c", script),
        env={**os.environ, "TMPDIR": str(locks)},
        check=True,
    )
    executor = RecordingExecutor()

    with pytest.raises(ComposeEndpointsBusyError, match="kept or interrupted") as error:
        _run(_locked(_project(), executor))

    assert executor.seen == []
    # Left in place, they hold their names and the next server answers 503.
    assert "label io.nanofaas.managed=true" in str(error.value)


def test_every_plan_holds_the_endpoints_before_it_uses_the_shared_registry():
    """An offload run released the registry while a validation was pushing to it."""
    from nanolab import plans

    users = [
        path.name
        for path in Path(next(iter(plans.__path__))).glob("*.py")
        if "docker_registry_resource(" in path.read_text()
    ]

    assert users == []


def test_the_shared_registry_requires_the_endpoints_lock():
    executor = RecordingExecutor()
    workflow = Workflow(workflow_id="registry")
    _endpoints, registry = local_registry(executor)
    workflow.add(Use(), requires=(registry,))

    titles = [unit.task.title for unit in workflow.compile().tasks]

    assert titles[:3] == [
        "Acquire Compose endpoints on test:host",
        "Acquire local registry",
        "Use project",
    ]
