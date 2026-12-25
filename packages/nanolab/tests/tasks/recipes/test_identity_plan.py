"""Pin identity-check arguments and lifetimes before consolidating their builder."""

from pathlib import Path
from typing import Any

import pytest
from sonata_engine import Steps
from sonata_tasks.execution.bindings import RoleBindings

from nanolab.tasks.compose import DockerComposeProject
from nanolab.tasks.loadtest import build_loadtest_workflow
from nanolab.tasks.recipes.kubernetes import RecipeKubernetesImageCheckTask
from nanolab.tasks.recipes.validation import (
    RecipeImageCheckTask,
    RecipeMetadataCheckTask,
)
from nanolab.tasks.recipes.workflow import RecipeBinding
from nanolab.tasks.resource_tasks import call, resource_of
from nanolab.tasks.validation.workflow import (
    ValidateFunction,
    ValidateWorkflowRequest,
    build_validate_workflow,
)
from tests.tasks.recipes.test_validation import RecordingExecutor, distribution


@pytest.mark.parametrize("consumer", ["validate", "loadtest"])
@pytest.mark.parametrize("explicit_cwd", [False, True])
def test_container_consumers_check_identity_before_functions_with_same_dependencies(
    tmp_path: Path, consumer: str, explicit_cwd: bool
):
    published = resource_of(
        "Published recipe", lambda _: distribution(tmp_path), lambda _i, _v: None
    )
    prerequisite = resource_of("Site", lambda _: None, lambda _i, _v: None)
    server = resource_of("Server", lambda _: None, lambda _i, _v: None)
    project = DockerComposeProject(
        name="identity",
        file=tmp_path / "compose.yaml",
        ready_url="http://localhost/ready",
    )
    binding = RecipeBinding(
        published,
        {"word-stats-java": ("word-stats", "java")},
        tmp_path / "run",
        project,
    )
    request = ValidateWorkflowRequest(
        backend="container",
        functions=(ValidateFunction("word-stats-java", "unused", "{}", ("unused",)),),
        recipe=binding,
    )
    executor = RecordingExecutor()
    bindings = RoleBindings({"host": executor, "stack": executor})
    kwargs: dict[str, Any] = {
        "cwd": tmp_path if explicit_cwd else None,
        "requires": (prerequisite,),
        "control_plane_process": lambda: server,
        "local_endpoint": "http://127.0.0.1:23456",
    }
    if consumer == "validate":
        workflow = build_validate_workflow(request, bindings, **kwargs)
    else:
        workflow = build_loadtest_workflow(
            request,
            bindings,
            load=Steps(title="Load", steps=(call("Run", lambda _: None),)),
            **kwargs,
        )
    tasks = workflow.compile().tasks
    metadata = next(t for t in tasks if isinstance(t.task, RecipeMetadataCheckTask))
    image = next(
        t
        for t in tasks
        if isinstance(t.task, RecipeImageCheckTask) and t.task.function is None
    )
    assert (
        metadata.required_resources
        == image.required_resources
        == (prerequisite, server, published)
    )
    assert isinstance(metadata.task, RecipeMetadataCheckTask)
    assert isinstance(image.task, RecipeImageCheckTask)
    assert metadata.task.distribution is image.task.distribution is published
    assert metadata.task.run_dir == image.task.run_dir == binding.run_dir
    assert metadata.task.endpoint == "http://127.0.0.1:23456"
    assert metadata.task.role == "host"
    assert image.task.project is project
    assert image.task.cwd == (tmp_path if explicit_cwd else Path.cwd())
    first_function = next(t for t in tasks if t.task.title == "Acquire word-stats-java")
    assert tasks.index(metadata) < tasks.index(image) < tasks.index(first_function)
    assert executor.specs == []
    assert not binding.run_dir.exists()


def test_kubernetes_identity_checks_keep_distribution_and_server_dependencies(tmp_path):
    published = resource_of(
        "Published recipe", lambda _: distribution(tmp_path), lambda _i, _v: None
    )
    binding = RecipeBinding(
        published, {"word-stats-java": ("word-stats", "java")}, tmp_path / "run"
    )
    request = ValidateWorkflowRequest(
        backend="k8s",
        functions=(ValidateFunction("word-stats-java", "unused", "{}", ("unused",)),),
        recipe=binding,
    )
    executor = RecordingExecutor()
    compiled = build_validate_workflow(
        request, RoleBindings({"host": executor, "stack": executor}), cwd=tmp_path
    ).compile()
    tasks = compiled.tasks
    assert compiled.fingerprint.startswith("sha256:")
    metadata = next(t for t in tasks if isinstance(t.task, RecipeMetadataCheckTask))
    image = next(
        t
        for t in tasks
        if isinstance(t.task, RecipeKubernetesImageCheckTask)
        and t.task.deployment == "nanofaas-control-plane"
    )
    assert metadata.required_resources == image.required_resources
    assert published in metadata.required_resources
    assert isinstance(metadata.task, RecipeMetadataCheckTask)
    assert isinstance(image.task, RecipeKubernetesImageCheckTask)
    assert metadata.task.role == image.task.role == "stack"
    assert metadata.task.endpoint in metadata.required_resources
    assert executor.specs == []


@pytest.mark.parametrize("consumer", ["validate", "loadtest"])
def test_identity_guard_detects_a_wrong_endpoint(tmp_path, monkeypatch, consumer):
    original = RecipeMetadataCheckTask.__init__

    def wrong_endpoint(self, *args, **kwargs):
        kwargs["endpoint"] = "http://wrong-server.invalid"
        original(self, *args, **kwargs)

    monkeypatch.setattr(RecipeMetadataCheckTask, "__init__", wrong_endpoint)
    with pytest.raises(AssertionError):
        test_container_consumers_check_identity_before_functions_with_same_dependencies(
            tmp_path, consumer, True
        )


def test_literal_metadata_endpoint_preserves_existing_journal_payload(tmp_path):
    published = resource_of(
        "Published recipe", lambda _: distribution(tmp_path), lambda _i, _v: None
    )
    task = RecipeMetadataCheckTask(
        published,
        executor=RecordingExecutor(),
        run_dir=tmp_path,
        endpoint="http://127.0.0.1:23456",
    )
    assert task._fingerprint_payload() == {
        "distribution": "Published recipe",
        "endpoint": "http://127.0.0.1:23456",
    }
