from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from sonata_engine import TaskInputs, Workflow
from sonata_tasks.command import CommandTask
from sonata_tasks.execution.bindings import RoleBindings
from sonata_tasks.execution.models import CommandTaskSpec, TaskResult

from nanolab.tasks.compose import DockerComposeProject, compose_endpoints_lock
from nanolab.tasks.platform import Backend, PlatformFunction, add_platform
from nanolab.tasks.recipes.validation import (
    RecipeFunctionRegisterTask,
    RecipeImageCheckTask,
    RecipeMetadataCheckTask,
    recipe_compose_resource,
)
from nanolab.tasks.recipes.workflow import (
    RecipeBinding,
    RecipeComponent,
    RecipeDistribution,
    RecipeImage,
)
from nanolab.tasks.resource_tasks import acquire_now, call, resource_of
from nanolab.tasks.validation.workflow import (
    ValidateFunction,
    ValidateWorkflowRequest,
    build_validate_workflow,
)
from tests.cli_responses import registration_stdout


class RecordingExecutor:
    def __init__(self) -> None:
        self.specs: list[CommandTaskSpec] = []

    def binding_key(self, role: str) -> str:
        return role

    def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
        self.specs.append(task)
        stdout = registration_stdout(task.argv) or "ok"
        return TaskResult(task_id="", status="passed", return_code=0, stdout=stdout)


@pytest.mark.parametrize("backend", ["container", "containerd", "k8s"])
@pytest.mark.parametrize("attach_later", [False, True])
def test_recipe_owns_platform_builds(
    tmp_path: Path, backend: Backend, attach_later: bool
) -> None:
    def unexpected_acquire(_inputs: TaskInputs) -> RecipeDistribution:
        raise AssertionError("Compilation must not publish a recipe")

    published = resource_of(
        "Published recipe",
        unexpected_acquire,
        lambda _inputs, _value: None,
    )
    binding = RecipeBinding(
        distribution=published,
        functions={"word-stats-java": ("word-stats", "java")},
        run_dir=tmp_path / "run",
    )
    function = PlatformFunction(
        name="word-stats-java",
        image="unused:tag",
        payload="{}",
        build_argv=("./gradlew", "bootJar"),
        image_build_argv=("docker", "build", "."),
    )
    request = ValidateWorkflowRequest(
        backend=backend,
        functions=(function,),
        push_function_images=True,
        recipe=None if attach_later else binding,
    )
    if attach_later:
        request = replace(request, recipe=binding)
    executor = RecordingExecutor()
    workflow = Workflow(workflow_id="recipe-build-ownership")
    platform = add_platform(workflow, request, executor=executor)
    workflow.add(
        CommandTask(title="Use platform", argv=("true",), executor=executor),
        requires=platform.functions,
    )

    titles = [entry.task.title for entry in workflow.compile().tasks]
    assert not any(title.startswith(("Build", "Push")) for title in titles)
    assert titles.index("Published recipe") < titles.index("Acquire word-stats-java")
    assert not (request.build_images or request.build_control_plane)
    assert not request.push_function_images
    assert executor.specs == []
    assert not binding.run_dir.exists()


def distribution(tmp_path: Path) -> RecipeDistribution:
    return RecipeDistribution(
        tmp_path / "distribution.json",
        "abc",
        "run-1",
        None,
        ("build-metadata", "container-deployment-provider"),
        (
            RecipeComponent(
                "control-plane",
                "control-plane",
                "java",
                "jvm",
                RecipeImage(
                    "registry/control-plane:run-1",
                    "sha256:cp",
                    "published",
                    "sha256:c1",
                ),
                "recipe-v2-jvm",
                "c2",
            ),
            RecipeComponent(
                "function",
                "word-stats",
                "java",
                "jvm",
                RecipeImage(
                    "registry/word-stats:run-1", "sha256:fn", "published", "sha256:f1"
                ),
                None,
                None,
            ),
        ),
    )


def acquire_in_workflow(resource):
    """Acquire `resource` under the workflow runner, as a plan does."""
    seen = []
    workflow = Workflow("acquire")
    workflow.add(
        call("use", lambda inputs: seen.append(inputs.resource(resource))),
        requires=(resource,),
    )
    workflow.run()
    return seen[0]


@pytest.mark.parametrize("mode", ["native", "jvm", "rust"])
def test_helm_runtime_limits_follow_the_acquired_recipe(tmp_path, mode):
    from nanolab.tasks.platform import _helm_release_with_endpoint

    original = distribution(tmp_path)
    value = replace(
        original,
        components=(
            replace(
                original.control_plane(),
                mode=mode,
                sdk="rust" if mode == "rust" else "java",
            ),
            original.components[1],
        ),
    )
    resource = resource_of("distribution", lambda _: value, lambda *_: None)
    binding = RecipeBinding(distribution=resource, functions={}, run_dir=tmp_path)
    request = ValidateWorkflowRequest(
        backend="k8s",
        functions=(
            PlatformFunction(
                name="fn", image="image", payload="{}", build_argv=("true",)
            ),
        ),
        recipe=binding,
        helm_values=(
            "--set",
            "controlPlane.resources.limits.cpu=4",
            "--set",
            "controlPlane.jvm.ioWorkerCount=4",
        ),
    )

    class HelmExecutor(RecordingExecutor):
        def run(self, task, *, dry_run=False):
            self.specs.append(task)
            return TaskResult(
                task_id="",
                status="passed",
                return_code=0,
                stdout="10.1.2.3" if task.argv[0] == "kubectl" else "ok",
            )

    executor = HelmExecutor()
    release = _helm_release_with_endpoint(request, executor, tmp_path, ())
    if mode == "rust":
        with pytest.raises(ValueError, match="helm_values"):
            acquire_in_workflow(release)
        assert not executor.specs
        return
    result = acquire_in_workflow(release)
    assert result == "http://10.1.2.3:8080"
    args = executor.specs[0].argv
    assert "controlPlane.image.repository=registry/control-plane" in args
    assert "controlPlane.image.tag=run-1" in args
    if mode == "native":
        assert "controlPlane.resources.limits.cpu=4" in args
        assert "controlPlane.jvm.ioWorkerCount=" in args
        assert "controlPlane.resources.limits.cpu=1" not in args
        assert "controlPlane.jvm.ioWorkerCount=4" not in args
    else:
        assert "controlPlane.resources.limits.cpu=4" in args
        assert "controlPlane.jvm.ioWorkerCount=4" in args


@pytest.mark.parametrize("recipe", [False, True])
def test_one_helm_chain_installs_resolves_and_uninstalls_the_same_release(
    tmp_path, recipe
):
    from nanolab.tasks.platform import _helm_release_with_endpoint

    value = distribution(tmp_path)
    resource = resource_of("distribution", lambda _: value, lambda *_: None)
    request = ValidateWorkflowRequest(
        backend="k8s",
        functions=(
            PlatformFunction(
                name="fn", image="image", payload="{}", build_argv=("true",)
            ),
        ),
        recipe=(
            RecipeBinding(distribution=resource, functions={}, run_dir=tmp_path)
            if recipe
            else None
        ),
        helm_values=() if recipe else ("--set", "controlPlane.image.tag=static"),
    )

    class HelmExecutor(RecordingExecutor):
        def run(self, task, *, dry_run=False):
            self.specs.append(task)
            return TaskResult(
                task_id="",
                status="passed",
                return_code=0,
                stdout="10.1.2.3" if task.argv[0] == "kubectl" else "ok",
            )

    executor = HelmExecutor()
    release = _helm_release_with_endpoint(request, executor, tmp_path, ())

    assert acquire_in_workflow(release) == "http://10.1.2.3:8080"
    helm = [spec.argv for spec in executor.specs if spec.argv[0] == "helm"]
    assert [argv[1] for argv in helm] == ["upgrade", "uninstall"]
    tag = "controlPlane.image.tag=" + ("run-1" if recipe else "static")
    assert tag in helm[0]
    assert release.requires == ((resource,) if recipe else ())


def test_recipe_registers_report_image(tmp_path: Path) -> None:

    value = distribution(tmp_path)
    resource = resource_of(
        "distribution",
        lambda _inputs: value,
        lambda _inputs, _value: None,
    )
    inputs = TaskInputs._for_resources({resource: value}, {resource})
    executor = RecordingExecutor()
    function = PlatformFunction(
        name="word-stats-java",
        image="wrong-default:tag",
        payload="{}",
        build_argv=("true",),
    )

    RecipeFunctionRegisterTask(
        function,
        recipe_name="word-stats",
        sdk="java",
        distribution=resource,
        endpoint="http://127.0.0.1:8080",
        executor=executor,
        role="host",
    ).run(inputs)

    register = next(
        spec for spec in executor.specs if "/v1/functions" in " ".join(spec.argv)
    )
    payload = json.loads(register.argv[register.argv.index("--data") + 1])
    assert payload["image"] == "registry/word-stats:run-1"
    assert payload["name"] == "word-stats-java"


def test_recipe_compose_uses_report_image_without_build(tmp_path: Path) -> None:

    value = distribution(tmp_path)
    resource = resource_of(
        "distribution",
        lambda _inputs: value,
        lambda _inputs, _value: None,
    )
    inputs = TaskInputs._for_resources({resource: value}, {resource})
    executor = RecordingExecutor()
    project = DockerComposeProject(
        name="nanofaas-validate",
        file=Path("deploy/compose/compose.yaml"),
        ready_url="http://localhost:8081/ready",
    )

    compose = recipe_compose_resource(
        project,
        distribution=resource,
        executor=executor,
        cwd=tmp_path,
        endpoints=compose_endpoints_lock(executor=executor, role="host"),
    )
    acquire_now(compose, inputs)

    up = next(spec for spec in executor.specs if "up" in spec.argv)
    assert "--no-build" in up.argv
    assert "--build" not in up.argv
    assert (
        up.options.env["NANOFAAS_CONTROL_PLANE_IMAGE"] == "registry/control-plane:run-1"
    )


def test_validation_rejects_unselected_recipe_component(tmp_path: Path) -> None:

    from nanolab.tasks.recipes.workflow import require_validation_distribution

    value = distribution(tmp_path)
    extra = RecipeComponent(
        "function",
        "unexpected",
        "java",
        "jvm",
        RecipeImage(
            "registry/unexpected:run-1", "sha256:extra", "published", "sha256:ex"
        ),
        None,
        None,
    )
    with pytest.raises(ValueError, match="selected functions"):
        require_validation_distribution(
            replace(value, components=(*value.components, extra)),
            functions=(("word-stats", "java"),),
        )


def test_control_plane_image_check_uses_compose_working_directory(
    tmp_path: Path,
) -> None:

    from nanolab.tasks.recipes.validation import RecipeImageCheckTask

    value = distribution(tmp_path)
    resource = resource_of(
        "distribution",
        lambda _inputs: value,
        lambda _inputs, _value: None,
    )
    inputs = TaskInputs._for_resources({resource: value}, {resource})

    class ImageExecutor(RecordingExecutor):
        def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
            self.specs.append(task)
            output = "container-1" if "ps" in task.argv else "sha256:cp"
            return TaskResult(task_id="", status="passed", return_code=0, stdout=output)

    executor = ImageExecutor()
    project = DockerComposeProject(
        name="nanofaas-validate",
        file=Path("deploy/compose/compose.yaml"),
        ready_url="http://localhost:8081/ready",
    )
    RecipeImageCheckTask(
        resource, executor=executor, run_dir=tmp_path, project=project, cwd=tmp_path
    ).run(inputs)
    compose_ps = next(spec for spec in executor.specs if "ps" in spec.argv)
    assert compose_ps.options.cwd == tmp_path


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("not-json", "Invalid build metadata response"),
        (
            json.dumps(
                {
                    "modules": ["build-metadata", "container-deployment-provider"],
                    "build": {
                        "type": "jvm",
                        "variant": "wrong-variant",
                        "optimization": "c2",
                    },
                }
            ),
            "differs from recipe",
        ),
    ],
)
def test_failed_metadata_check_retains_raw_response(
    tmp_path: Path, body: str, message: str
) -> None:
    value = distribution(tmp_path)
    resource = resource_of(
        "distribution",
        lambda _inputs: value,
        lambda _inputs, _value: None,
    )
    inputs = TaskInputs._for_resources({resource: value}, {resource})

    class MetadataExecutor(RecordingExecutor):
        def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
            self.specs.append(task)
            return TaskResult(task_id="", status="passed", return_code=0, stdout=body)

    with pytest.raises(RuntimeError, match=message):
        RecipeMetadataCheckTask(
            resource,
            executor=MetadataExecutor(),
            run_dir=tmp_path,
            endpoint="http://127.0.0.1:8080",
        ).run(inputs)

    assert (tmp_path / "build-metadata.json").read_text() == body


def test_failed_image_check_retains_inspected_image_id(tmp_path: Path) -> None:
    value = distribution(tmp_path)
    resource = resource_of(
        "distribution",
        lambda _inputs: value,
        lambda _inputs, _value: None,
    )
    inputs = TaskInputs._for_resources({resource: value}, {resource})

    class ImageExecutor(RecordingExecutor):
        def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
            self.specs.append(task)
            output = "container-1" if "ps" in task.argv else "sha256:unexpected"
            return TaskResult(task_id="", status="passed", return_code=0, stdout=output)

    project = DockerComposeProject(
        name="nanofaas-validate",
        file=Path("deploy/compose/compose.yaml"),
        ready_url="http://localhost:8081/ready",
    )
    with pytest.raises(RuntimeError, match="sha256:unexpected"):
        RecipeImageCheckTask(
            resource,
            executor=ImageExecutor(),
            run_dir=tmp_path,
            project=project,
            cwd=tmp_path,
        ).run(inputs)

    assert json.loads(
        (tmp_path / "image-control-plane-control-plane.json").read_text()
    ) == {
        "container": "container-1",
        "imageId": "sha256:unexpected",
        "reference": "registry/control-plane:run-1",
    }


def test_missing_compose_container_retains_observed_response(tmp_path: Path) -> None:
    value = distribution(tmp_path)
    resource = resource_of(
        "distribution",
        lambda _inputs: value,
        lambda _inputs, _value: None,
    )
    inputs = TaskInputs._for_resources({resource: value}, {resource})

    class EmptyComposeExecutor(RecordingExecutor):
        def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
            self.specs.append(task)
            return TaskResult(task_id="", status="passed", return_code=0, stdout="")

    project = DockerComposeProject(
        name="nanofaas-validate",
        file=Path("deploy/compose/compose.yaml"),
        ready_url="http://localhost:8081/ready",
    )
    with pytest.raises(RuntimeError, match="container was not found"):
        RecipeImageCheckTask(
            resource,
            executor=EmptyComposeExecutor(),
            run_dir=tmp_path,
            project=project,
            cwd=tmp_path,
        ).run(inputs)

    assert json.loads((tmp_path / "compose-ps-control-plane.json").read_text()) == {
        "stdout": ""
    }


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("compose-ready", "failed"),
        ("metadata", "metadata differs from recipe"),
        ("control-image", "sha256:unexpected"),
        ("invoke", "invocation did not report success"),
        ("function-image", "sha256:unexpected"),
    ],
)
def test_recipe_failure_releases_acquired_resources(
    tmp_path: Path, failure: str, message: str
) -> None:
    events: list[str] = []
    value = distribution(tmp_path)
    registry = resource_of(
        "Local registry",
        lambda _inputs: events.append("registry-up"),
        lambda _inputs, _value: events.append("registry-down"),
    )
    published = resource_of(
        "Published recipe",
        lambda _inputs: value,
        lambda _inputs, _value: None,
        requires=(registry,),
    )
    project = DockerComposeProject(
        name="nanofaas-validate",
        file=Path("deploy/compose/compose.yaml"),
        ready_url="http://localhost:8081/ready",
    )

    class FailureExecutor(RecordingExecutor):
        def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
            self.specs.append(task)
            command = " ".join(task.argv)
            events.append(command)
            if failure == "compose-ready" and project.ready_url in command:
                return TaskResult(task_id="", status="failed", return_code=1)
            if "/modules/build-metadata" in command:
                variant = "wrong" if failure == "metadata" else "recipe-v2-jvm"
                output = json.dumps(
                    {
                        "modules": ["build-metadata", "container-deployment-provider"],
                        "build": {
                            "type": "jvm",
                            "variant": variant,
                            "optimization": "c2",
                        },
                    }
                )
            elif " ps -q control-plane" in command:
                output = "container-1"
            elif task.argv[:2] == ("docker", "ps"):
                output = "a" * 64
            elif "docker inspect --format={{json .}}" in command:
                output = json.dumps(
                    {
                        "Id": "a" * 64,
                        "State": {"Running": True},
                        "Image": "sha256:unexpected"
                        if failure == "function-image"
                        else "sha256:fn",
                        "Config": {
                            "Labels": {
                                "io.nanofaas.managed": "true",
                                "io.nanofaas.function": "word-stats-java",
                                "io.nanofaas.replica": "1",
                            }
                        },
                    }
                )
            elif "docker inspect --format {{.Image}}" in command:
                output = (
                    "sha256:unexpected" if failure == "control-image" else "sha256:cp"
                )
            elif ":invoke" in command:
                status = "error" if failure == "invoke" else "success"
                output = json.dumps({"status": status, "output": "ok"})
            else:
                output = registration_stdout(task.argv) or "ok"
            return TaskResult(task_id="", status="passed", return_code=0, stdout=output)

    executor = FailureExecutor()
    compose = recipe_compose_resource(
        project,
        distribution=published,
        executor=executor,
        cwd=tmp_path,
        requires=(registry,),
        endpoints=compose_endpoints_lock(executor=executor, role="host"),
    )
    binding = RecipeBinding(
        distribution=published,
        functions={"word-stats-java": ("word-stats", "java")},
        project=project,
        run_dir=tmp_path,
    )
    function = ValidateFunction(
        name="word-stats-java",
        image="unused:tag",
        payload='{"text":"a b"}',
        build_argv=("true",),
    )
    workflow = build_validate_workflow(
        ValidateWorkflowRequest(
            backend="container",
            functions=(function,),
            build_images=False,
            recipe=binding,
        ),
        RoleBindings({"host": executor}),
        cwd=tmp_path,
        requires=(registry, published, compose),
    )

    with pytest.raises(RuntimeError, match=message):
        workflow.run()

    assert events[0] == "registry-up"
    assert events[-1] == "registry-down"
    down = [
        i
        for i, event in enumerate(events)
        if "docker compose" in event and " down " in event
    ]
    assert len(down) == 2  # pre-run clear, then compensation or release
    assert down[-1] < len(events) - 1
    deletes = [
        i for i, event in enumerate(events) if "curl" in event and "-X DELETE" in event
    ]
    if failure in {"invoke", "function-image"}:
        assert len(deletes) == 1
        assert deletes[0] < down[-1]
    else:
        assert not deletes


@pytest.mark.parametrize("catalog_sdk", ["exec", "bash"])
def test_bash_recipe_registers_published_image_for_exec_catalog(
    tmp_path: Path, catalog_sdk: str
) -> None:

    from nanolab.tasks.recipes.workflow import require_validation_distribution

    original = distribution(tmp_path)
    function_component = replace(
        original.components[1],
        sdk="bash",
        mode="container",
        image=replace(
            original.components[1].image,
            reference="127.0.0.1:5000/nanofaas/bash-word-stats:run-1",
        ),
    )
    control_plane = replace(
        original.components[0],
        image=replace(
            original.components[0].image,
            reference="127.0.0.1:5000/nanofaas/control-plane:run-1",
        ),
    )
    value = replace(original, components=(control_plane, function_component))
    require_validation_distribution(value, functions=(("word-stats", catalog_sdk),))
    resource = resource_of(
        "Bash distribution",
        lambda _inputs: value,
        lambda _inputs, _value: None,
    )
    executor = RecordingExecutor()
    function = PlatformFunction(
        name="word-stats-exec",
        image="wrong-default:tag",
        payload="{}",
        build_argv=("true",),
    )
    RecipeFunctionRegisterTask(
        function,
        recipe_name="word-stats",
        sdk=catalog_sdk,
        distribution=resource,
        endpoint="http://127.0.0.1:8080",
        executor=executor,
        role="host",
    ).run(TaskInputs._for_resources({resource: value}, {resource}))
    registration = executor.specs[-1]
    payload = json.loads(registration.argv[registration.argv.index("--data") + 1])
    assert payload["image"] == "127.0.0.1:5000/nanofaas/bash-word-stats:run-1"
    assert payload["name"] == "word-stats-exec"
    with pytest.raises(ValueError, match="selected functions"):
        require_validation_distribution(value, functions=(("word-stats", "python"),))


def test_recipe_service_selection_and_registration_keep_component_kind(
    tmp_path: Path,
) -> None:

    from nanolab.tasks.recipes.workflow import require_validation_distribution

    original = distribution(tmp_path)
    components = tuple(
        replace(
            c,
            image=replace(c.image, reference=f"127.0.0.1:5000/nanofaas/{c.name}:run-1"),
        )
        for c in original.components
    )
    service = replace(
        components[1],
        kind="service",
        image=replace(
            components[1].image, reference="127.0.0.1:5000/nanofaas/service:run-1"
        ),
    )
    value = replace(original, components=(*components, service))
    require_validation_distribution(
        value, functions=(("word-stats", "java"),), services=(("word-stats", "java"),)
    )
    with pytest.raises(ValueError, match="selected services"):
        require_validation_distribution(value, functions=(("word-stats", "java"),))
    with pytest.raises(ValueError, match="selected services"):
        require_validation_distribution(
            value, functions=(("word-stats", "java"),), services=(("other", "java"),)
        )
    resource = resource_of(
        "distribution",
        lambda _inputs: value,
        lambda _inputs, _value: None,
    )
    executor = RecordingExecutor()
    RecipeFunctionRegisterTask(
        PlatformFunction(
            name="service-echo", image="wrong", payload="{}", build_argv=("true",)
        ),
        recipe_name="word-stats",
        sdk="java",
        kind="service",
        distribution=resource,
        endpoint="http://localhost:8080",
        executor=executor,
        role="host",
    ).run(TaskInputs._for_resources({resource: value}, {resource}))
    registration = executor.specs[-1]
    payload = json.loads(registration.argv[registration.argv.index("--data") + 1])
    assert payload["image"] == "127.0.0.1:5000/nanofaas/service:run-1"
    assert payload["executionMode"] == "DEPLOYMENT"

    class ImageExecutor(RecordingExecutor):
        def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
            return TaskResult(
                task_id="",
                status="passed",
                return_code=0,
                stdout=(
                    "a" * 64
                    if task.argv[:2] == ("docker", "ps")
                    else json.dumps(
                        {
                            "Id": "a" * 64,
                            "State": {"Running": True},
                            "Image": "sha256:service",
                            "Config": {
                                "Labels": {
                                    "io.nanofaas.managed": "true",
                                    "io.nanofaas.function": "service-echo",
                                    "io.nanofaas.replica": "1",
                                }
                            },
                        }
                    )
                ),
            )

    service_value = replace(
        value,
        components=(
            *components,
            replace(service, image=replace(service.image, id="sha256:service")),
        ),
    )
    project = DockerComposeProject(
        name="test", file=Path("compose.yaml"), ready_url="http://localhost/ready"
    )
    check = RecipeImageCheckTask(
        resource,
        executor=ImageExecutor(),
        run_dir=tmp_path,
        project=project,
        cwd=tmp_path,
        function=("service-echo", "word-stats", "java"),
        kind="service",
    )
    check.run(TaskInputs._for_resources({resource: service_value}, {resource}))
    evidence = json.loads((tmp_path / "image-service-word-stats.json").read_text())
    assert evidence["container"] == "a" * 64
    assert evidence["reference"] == "127.0.0.1:5000/nanofaas/service:run-1"
    with pytest.raises(RuntimeError, match="Running image"):
        check.run(TaskInputs._for_resources({resource: value}, {resource}))


@pytest.mark.parametrize("published", [True, False])
@pytest.mark.parametrize("historical", [True, False])
def test_server_metadata_uses_server_commit_and_keeps_staging_check(
    tmp_path, historical, published
):
    from nanolab.tasks.recipes.workflow import read_distribution
    from tests.tasks.recipes.test_workflow import _report, _write_recipe

    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    report = _report(recipe, "run-1", "published" if published else "built")
    platform = report["source"]
    server = {"revision": "java-sha", "dirty": False}
    if not historical:
        report["components"][0]["source"] = server
    path = tmp_path / "distribution.json"
    path.write_text(json.dumps(report))
    value = read_distribution(
        path, recipe=recipe, tag="run-1", published=published, expected_source=platform
    )
    resource = resource_of("distribution", lambda _: value, lambda *_: None)
    inputs = TaskInputs._for_resources({resource: value}, {resource})
    data = {
        **(platform if historical else server),
        "modules": report["modules"],
        "build": {"type": "jvm", "variant": "recipe-v2-jvm", "optimization": "c2"},
    }

    class Executor(RecordingExecutor):
        def run(self, task, *, dry_run=False):
            return TaskResult(
                task_id="", status="passed", return_code=0, stdout=json.dumps(data)
            )

    task = RecipeMetadataCheckTask(
        resource,
        executor=Executor(),
        run_dir=tmp_path,
        endpoint="http://127.0.0.1:8080",
    )
    task.run(inputs)
    data.update(server if historical else platform)
    with pytest.raises(RuntimeError, match="revision"):
        task.run(inputs)
    with pytest.raises(ValueError, match="source differs"):
        read_distribution(
            path,
            recipe=recipe,
            tag="run-1",
            published=published,
            expected_source=server,
        )


@pytest.mark.parametrize("mode", ["jvm", "native", "rust"])
@pytest.mark.parametrize("provider", ["container", "k8s", "containerd"])
def test_server_metadata_by_runtime(tmp_path, mode, provider):
    from nanolab.tasks.recipes.validation import verify_server_metadata

    original = distribution(tmp_path)
    source = {"revision": "a" * 40, "dirty": False}
    rust = mode == "rust"
    component = replace(
        original.control_plane(),
        source=source,
        mode=mode,
        sdk="rust" if rust else "java",
        rust={"profile": "release"} if rust else None,
        variant=None if rust else "test",
        optimization=None if rust else "3",
    )
    expected = replace(
        original,
        modules=(f"{provider}-deployment-provider", "build-metadata"),
        components=(component,),
    )
    build = {
        "type": mode,
        "variant": "release" if rust else "test",
        "optimization": "3",
    }
    data = {**source, "build": build, "modules": list(expected.modules)}
    verify_server_metadata(data, expected)
    for mutation in (
        {"revision": "b" * 40},
        {"dirty": True},
        {"dirty": 0},
        {"modules": ["build-metadata"]},
        {"build": {**build, "type": "wrong"}},
        {"build": {**build, "variant": "wrong"}},
        {"build": {**build, "optimization": "1"}},
    ):
        with pytest.raises(RuntimeError, match="differs from recipe"):
            verify_server_metadata({**data, **mutation}, expected)
    if rust:
        with pytest.raises(RuntimeError, match="profile"):
            verify_server_metadata(
                data,
                replace(
                    expected, components=(replace(component, rust={"profile": "dev"}),)
                ),
            )
