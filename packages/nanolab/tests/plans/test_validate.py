import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml
from sonata_engine import Workflow
from sonata_tasks.execution.bindings import RoleBindings
from sonata_tasks.registry import docker_registry_resource
from sonata_tasks.tasks.models import CommandTaskSpec, TaskResult

from nanolab.application.functions import resolve_function, sonata_function
from nanolab.config.environment import EnvironmentConfig
from nanolab.config.scenario import ScenarioConfig
from nanolab.functions.catalog import list_functions
from nanolab.plans.validate import build_validate_plan
from nanolab.workspace.paths import discover_tool_root
from tests.catalog_fixture import make_function
from tests.cli_responses import registration_stdout

DEPLOYMENT_PAYLOAD = '{"spec":{"template":{"spec":{"containers":[{"resources":{}}]}}}}'
NANOLAB_ROOT = Path(__file__).resolve().parents[2]
ALL_HANDLER_ENVELOPE_FUNCTIONS = (
    "json-transform-exec",
    "json-transform-go",
    "json-transform-java",
    "json-transform-java-lite",
    "json-transform-javascript",
    "json-transform-python",
    "json-transform-rust",
    "one-shot-arithmetic-rust",
    "one-shot-matrix-rust",
    "one-shot-memory-rust",
    "one-shot-mixed-rust",
    "one-shot-sort-rust",
    "one-shot-workload-rust",
    "qr-code-exec",
    "qr-code-go",
    "qr-code-java",
    "qr-code-javascript",
    "qr-code-python",
    "qr-code-rust",
    "roman-numeral-exec",
    "roman-numeral-go",
    "roman-numeral-java",
    "roman-numeral-java-lite",
    "roman-numeral-javascript",
    "roman-numeral-python",
    "roman-numeral-rust",
    "word-stats-exec",
    "word-stats-go",
    "word-stats-java",
    "word-stats-java-lite",
    "word-stats-javascript",
    "word-stats-python",
    "word-stats-rust",
    "handler-envelope-java",
    "handler-envelope-exec",
    "handler-envelope-go",
    "handler-envelope-javascript",
    "handler-envelope-python",
    "binary-envelope-java",
)
HANDLER_ENVELOPE_FUNCTIONS = tuple(
    key for key in ALL_HANDLER_ENVELOPE_FUNCTIONS if not key.startswith("one-shot-")
)
EXCLUDED_HANDLER_ENVELOPE_FUNCTIONS = {"figlet-exec", "figlet-java", "mlimage-python"}


@dataclass
class RecordingExecutor:
    """Answer enough for a whole k8s run.

    It gives an address for the Service, a Deployment payload for the
    inspection, and success for everything else.
    """

    seen: list[CommandTaskSpec] = field(default_factory=list)

    def binding_key(self, role: str) -> str:
        return f"test-recording:{role}"

    def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
        self.seen.append(task)
        rendered = " ".join(task.argv)
        stdout = '{"status":"success","output":"ok"}'
        if task.argv[:2] == ("docker", "ps"):
            stdout = "a" * 64
        elif task.argv[:3] == ("docker", "inspect", "--format={{json .}}"):
            query = next(
                e for e in reversed(self.seen) if e.argv[:2] == ("docker", "ps")
            )
            function = next(
                a.removeprefix("label=io.nanofaas.function=")
                for a in query.argv
                if a.startswith("label=io.nanofaas.function=")
            )
            stdout = json.dumps(
                {
                    "Id": "a" * 64,
                    "State": {"Running": True},
                    "Config": {
                        "Labels": {
                            "io.nanofaas.managed": "true",
                            "io.nanofaas.function": function,
                            "io.nanofaas.replica": "1",
                        }
                    },
                    "HostConfig": {},
                }
            )
        elif "get service control-plane" in rendered:
            stdout = "10.43.0.7"
        elif "get deployment" in rendered:
            stdout = DEPLOYMENT_PAYLOAD
        elif ":enqueue" in rendered:
            stdout = '{"executionId":"queued-1","status":"queued"}'
        elif "/v1/executions/" in rendered:
            stdout = '{"executionId":"queued-1","status":"success"}'
        elif "/actuator/prometheus" in rendered:
            stdout = (
                'function_enqueue_total{function="word-stats-java"} 1\n'
                'function_success_total{function="word-stats-java"} 1\n'
            )
        stdout = registration_stdout(task.argv) or stdout
        return TaskResult(
            task_id=task.task_id, status="passed", return_code=0, stdout=stdout
        )

    def argv_for(self, fragment: str) -> tuple[str, ...]:
        for spec in self.seen:
            if fragment in " ".join(spec.argv):
                return spec.argv
        raise AssertionError(f"no command matching {fragment!r} among {len(self.seen)}")


def _plan(backend: str, **config: object) -> Workflow:
    environment = (
        EnvironmentConfig.model_validate(
            {
                "provider": "multipass",
                "roles": {"stack": {"name": "rootless-stack"}},
                "containerdMavenRepository": "/tmp/test-containerd-maven",
            }
        )
        if backend == "containerd"
        else None
    )
    return build_validate_plan(
        ScenarioConfig.model_validate(
            {
                "workflow": "validate",
                "backend": backend,
                "functions": ["word-stats-java"],
                **config,
            }
        ),
        RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
        environment=environment,
    )


def _argv(plan: Workflow, fragment: str) -> tuple[str, ...]:
    """Return the argv of the compiled task whose title contains `fragment`."""
    matches = [
        task.task.argv  # pyright: ignore[reportAttributeAccessIssue]
        for task in plan.compile().tasks
        if fragment in task.task.title
    ]
    assert len(matches) == 1, f"{fragment!r} matched {len(matches)} tasks"
    return matches[0]


@pytest.mark.nanofaas
def test_validate_plan_dispatches_k8s_tasks_to_stack_binding() -> None:
    host = RecordingExecutor()
    stack = RecordingExecutor()
    plan = build_validate_plan(
        ScenarioConfig(
            workflow="validate", backend="k8s", functions=["word-stats-java"]
        ),
        RoleBindings({"host": host, "stack": stack}),
    )

    # The workflow itself validates deploy, invoke and resource propagation.
    assert len(plan.compile().tasks) == 21
    assert host.seen == []


@pytest.mark.nanofaas
def test_validate_plan_selects_the_queue_modules_kubernetes_validation_exercises() -> (
    None
):
    build = _argv(_plan("k8s"), "Build control plane")

    assert "-PcontrolPlaneModules=k8s-deployment-provider,sync-queue" in build


@pytest.mark.nanofaas
def test_kubernetes_validation_runs_the_queue_burst_with_k6() -> None:
    stack = RecordingExecutor()
    plan = build_validate_plan(
        ScenarioConfig(
            workflow="validate", backend="k8s", functions=["word-stats-java"]
        ),
        RoleBindings({"host": RecordingExecutor(), "stack": stack}),
    )

    plan.run()

    burst = next(spec for spec in stack.seen if spec.argv[:2] == ("k6", "run"))
    assert "k8s-queue-burst.js" in " ".join(burst.argv)
    assert "NANOFAAS_FUNCTION=k8s-sync-queue" in burst.argv


@pytest.mark.nanofaas
def test_validate_plan_keeps_container_validation_local() -> None:
    host = RecordingExecutor()
    stack = RecordingExecutor()
    build_validate_plan(
        ScenarioConfig(
            workflow="validate", backend="container", functions=["word-stats-java"]
        ),
        RoleBindings({"host": host, "stack": stack}),
    )

    assert stack.seen == []


@pytest.mark.nanofaas
def test_containerd_plan_uses_rootless_resource_and_shared_http_checks() -> None:
    plan = _plan("containerd")
    titles = [task.task.title for task in plan.compile().tasks]

    assert "Acquire rootless containerd test runtime" in titles
    assert "Invoke word-stats-java" in titles
    assert "Inspect resources of word-stats-java replica 1" in titles
    assert not any("Docker Compose" in title for title in titles)
    assert not any(
        "docker inspect" in " ".join(getattr(task.task, "argv", ()))
        for task in plan.compile().tasks
    )
    assert "-PcontrolPlaneModules=containerd-deployment-provider" in _argv(
        plan, "Build control plane"
    )
    build = _argv(plan, "Build control plane")
    assert "-PcontainerdMavenLocal=true" in build
    assert any(
        arg.startswith("-Dmaven.repo.local=/home/ubuntu/nanolab-containerd-maven-")
        for arg in build
    )


@pytest.mark.nanofaas
def test_containerd_recovery_plan_uses_containerd_restart() -> None:
    titles = [
        task.task.title
        for task in _plan("containerd", persistentRecovery=True).compile().tasks
    ]

    assert "Recover word-stats-java after containerd control-plane restart" in titles
    assert "Acquire Docker Compose project nanofaas-recovery" not in titles


@pytest.mark.nanofaas
def test_persistent_recovery_container_plan_restarts_only_the_control_plane() -> None:
    plan = _plan("container", persistentRecovery=True)

    tasks = plan.compile().tasks
    titles = [task.task.title for task in tasks]
    assert "Clear interrupted managed containers" in titles
    assert "Acquire Docker Compose project nanofaas-recovery" in titles
    assert "Recover word-stats-java after control-plane restart" in titles


@pytest.mark.nanofaas
def test_the_compose_endpoints_are_held_before_anything_touches_the_daemon() -> None:
    """A second run must fail before it clears containers or adopts a registry.

    Recovery's cleanup removes managed containers by label, and the registry
    created by one run is removed by it: neither may run beside another run.
    """
    titles = [
        task.task.title
        for task in _plan("container", persistentRecovery=True).compile().tasks
    ]

    lock = [title for title in titles if title.startswith("Acquire Compose endpoints")]
    assert len(lock) == 1
    assert titles[0] == lock[0]
    assert titles[-1] == lock[0].replace("Acquire", "Release", 1)


@pytest.mark.nanofaas
def test_persistent_recovery_k8s_plan_restarts_only_the_control_plane() -> None:
    plan = _plan("k8s", persistentRecovery=True)

    titles = [task.task.title for task in plan.compile().tasks]
    assert "Recover word-stats-java after Kubernetes control-plane restart" in titles


@pytest.mark.nanofaas
def test_handler_envelope_validation_adds_a_contract_task_per_function() -> None:
    plan = build_validate_plan(
        ScenarioConfig.model_validate(
            {
                "workflow": "validate",
                "backend": "container",
                "functions": list(HANDLER_ENVELOPE_FUNCTIONS),
                "handler_envelope": True,
            }
        ),
        RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
    )

    titles = [task.task.title for task in plan.compile().tasks]
    assert "Verify qr-code-java HTTP envelope" in titles
    assert "Verify qr-code-python HTTP envelope" in titles
    assert "Verify handler-envelope-java HTTP envelope" in titles
    assert "Verify handler-envelope-python HTTP envelope" in titles
    assert "Verify binary-envelope-java HTTP envelope" in titles
    assert "Verify word-stats-java HTTP envelope" in titles


@pytest.mark.nanofaas
def test_handler_envelope_validation_requires_every_contract_function() -> None:
    with pytest.raises(ValueError, match="handler envelope requires qr-code-java"):
        build_validate_plan(
            ScenarioConfig.model_validate(
                {
                    "workflow": "validate",
                    "backend": "container",
                    "functions": [
                        key
                        for key in HANDLER_ENVELOPE_FUNCTIONS
                        if key != "qr-code-java"
                    ],
                    "handler_envelope": True,
                }
            ),
            RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
        )


@pytest.mark.nanofaas
@pytest.mark.parametrize(
    "include_one_shot", [False, pytest.param(True, marks=pytest.mark.one_shot)]
)
def test_handler_envelope_container_scenario_runs_every_deterministic_function(
    include_one_shot: bool,
) -> None:
    config = ScenarioConfig.model_validate(
        yaml.safe_load(
            (
                discover_tool_root() / "scenarios/handler-envelope-container.yaml"
            ).read_text()
        )
    )
    assert config.functions == list(ALL_HANDLER_ENVELOPE_FUNCTIONS)
    expected_functions = (
        ALL_HANDLER_ENVELOPE_FUNCTIONS
        if include_one_shot
        else HANDLER_ENVELOPE_FUNCTIONS
    )
    config = config.model_copy(update={"functions": list(expected_functions)})
    plan = build_validate_plan(
        config,
        RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
    )

    assert config.backend == "container"
    titles = [task.task.title for task in plan.compile().tasks]
    assert titles.count("Invoke handler-envelope-java") == 1
    qr_invocation = next(
        task.task.argv  # pyright: ignore[reportAttributeAccessIssue]
        for task in plan.compile().tasks
        if task.task.title == "Invoke qr-code-java"
    )
    assert qr_invocation[-2] == (
        '{"input":{"text":"https://example.org/invite/abc","size":256}}'
    )
    for key in expected_functions:
        assert titles.count(f"Invoke {resolve_function(config, key).name}") == 1


@pytest.mark.parametrize(
    "include_one_shot", [False, pytest.param(True, marks=pytest.mark.one_shot)]
)
def test_handler_envelope_container_excludes_only_nondeterministic_catalog_functions(
    nanofaas_root: Path,
    include_one_shot: bool,
) -> None:
    config = ScenarioConfig.model_validate(
        yaml.safe_load(
            (
                discover_tool_root() / "scenarios/handler-envelope-container.yaml"
            ).read_text()
        )
    )

    example_keys = {
        function.key
        for function in list_functions(nanofaas_root)
        if function.example_dir is not None
    }

    selected_keys = set(config.functions)
    if not include_one_shot:
        example_keys = {key for key in example_keys if not key.startswith("one-shot-")}
        selected_keys = {
            key for key in selected_keys if not key.startswith("one-shot-")
        }

    assert example_keys >= EXCLUDED_HANDLER_ENVELOPE_FUNCTIONS
    assert selected_keys == example_keys - EXCLUDED_HANDLER_ENVELOPE_FUNCTIONS


@pytest.mark.nanofaas
def test_handler_envelope_contracts_send_real_header_and_binary_sentinels() -> None:
    config = ScenarioConfig.model_validate(
        {
            "workflow": "validate",
            "backend": "container",
            "functions": list(HANDLER_ENVELOPE_FUNCTIONS),
            "handler_envelope": True,
        }
    )
    plan = build_validate_plan(
        config,
        RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
    )

    probe = _argv(plan, "Verify handler-envelope-java HTTP envelope")
    qr = _argv(plan, "Verify qr-code-java HTTP envelope")
    roman = _argv(plan, "Verify roman-numeral-java HTTP envelope")
    transform = _argv(plan, "Verify json-transform-java HTTP envelope")
    assert probe[-2] == (
        '{"input":{"message":"body-sentinel"},"headers":{"x-e2e-token":"forged"}}'
    )
    assert "X-E2E-Token: header-sentinel" in probe
    assert qr[-2] == '{"input":{"text":"https://example.org/invite/abc","size":256}}'
    assert roman[-2] == '{"input":{}}'
    assert transform[-2] == '{"input":{}}'
    plain = _argv(plan, "Verify word-stats-java HTTP envelope")
    assert (
        plain[-2]
        == sonata_function(resolve_function(config, "word-stats-java")).payload
    )
    for key in (
        "handler-envelope-exec",
        "handler-envelope-go",
        "handler-envelope-java",
        "handler-envelope-javascript",
        "handler-envelope-python",
    ):
        probe = _argv(
            plan, f"Verify {resolve_function(config, key).name} HTTP envelope"
        )
        assert (
            probe[-2] == '{"input":{"message":"body-sentinel"},'
            '"headers":{"x-e2e-token":"forged"}}'
        )
        assert "X-E2E-Token: header-sentinel" in probe
    binary = _argv(plan, "Verify binary-envelope-java HTTP envelope")
    assert binary[-2] == '{"input":{}}'


@pytest.mark.nanofaas
@pytest.mark.parametrize(
    ("marker", "error"),
    [
        ('"statusCode":200', "statusCode was 200"),
        ('"headers":{"Content-Type":"text/plain"}', "headers was"),
        ('"encoding":"utf-8"', "encoding was 'utf-8'"),
    ],
)
def test_plain_and_header_probe_contracts_reject_unexpected_api_markers(
    marker: str, error: str
) -> None:
    config = ScenarioConfig.model_validate(
        {
            "workflow": "validate",
            "backend": "container",
            "functions": list(HANDLER_ENVELOPE_FUNCTIONS),
            "handler_envelope": True,
        }
    )
    plan = build_validate_plan(
        config,
        RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
    )
    tasks = {task.task.title: task.task for task in plan.compile().tasks}
    responses = {
        **{
            resolve_function(config, key).name: (
                '{"status":"success","output":{"body":"body-sentinel",'
                f'"header":"header-sentinel"}},{marker}}}'
            )
            for key in (
                "handler-envelope-exec",
                "handler-envelope-go",
                "handler-envelope-java",
                "handler-envelope-javascript",
                "handler-envelope-python",
            )
        },
        "word-stats-java": f'{{"status":"success","output":"plain",{marker}}}',
    }

    for function_name, body in responses.items():
        verifier = tasks[f"Verify {function_name} HTTP envelope"].verify  # pyright: ignore[reportAttributeAccessIssue]
        assert verifier is not None
        with pytest.raises(RuntimeError, match=error):
            verifier(
                TaskResult(
                    task_id="",
                    status="passed",
                    return_code=0,
                    stdout="HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n"
                    + body,
                )
            )


@pytest.mark.nanofaas
def test_validate_plan_builds_java_lite_with_its_native_dockerfile() -> None:
    image_build = _argv(
        _plan("container", functions=["word-stats-java-lite"]),
        "Build image word-stats-java-lite",
    )

    assert image_build[-1].endswith("/functions/word-stats/java-lite")


@pytest.mark.nanofaas
def test_container_validation_builds_and_deploys_the_control_plane_with_compose() -> (
    None
):
    ids = [task.task_id for task in _plan("container").compile().tasks]

    assert ids == [
        "001.acquire-compose-endpoints-on-test-recording-host",
        "002.acquire-local-registry",
        "003.acquire-docker-compose-project-nanofaas-validate",
        "004.build-application-artifact-word-stats-java",
        "005.build-image-word-stats-java",
        "006.push-image-127-0-0-1-5000-nanofaas-java-word-stats-e2e",
        "007.acquire-word-stats-java",
        "008.invoke-word-stats-java",
        "009.inspect-resources-of-word-stats-java-replica-1",
        "010.release-word-stats-java",
        "011.release-docker-compose-project-nanofaas-validate",
        "012.release-local-registry",
        "013.release-compose-endpoints-on-test-recording-host",
    ]


@pytest.mark.nanofaas
def test_container_validation_owns_an_isolated_compose_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "nanolab.tasks.compose.docker_registry_resource",
        lambda **kwargs: docker_registry_resource(**kwargs, ready=lambda: True),
    )
    host = RecordingExecutor()
    plan = build_validate_plan(
        ScenarioConfig(
            workflow="validate",
            backend="container",
            functions=["word-stats-java"],
        ),
        RoleBindings({"host": host, "stack": RecordingExecutor()}),
    )

    plan.run()

    command = host.argv_for("docker compose")
    assert command[:3] == ("docker", "compose", "-f")
    assert Path(command[3]).is_file()
    assert command[4:6] == ("-p", "nanofaas-validate")


def test_async_load_enables_async_modules_on_the_compose_control_plane(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "nanolab.tasks.compose.docker_registry_resource",
        lambda **kwargs: docker_registry_resource(**kwargs, ready=lambda: True),
    )
    # A checkout with no payloads/ directory keeps the run offline-friendly:
    # async_load still enables the modules on the control plane, but there is
    # nothing to enqueue, so the fake executor never has to answer a verify.
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "build.gradle").touch()
    (checkout / "settings.gradle").touch()
    make_function(checkout, "word-stats", "java")

    host = RecordingExecutor()
    plan = build_validate_plan(
        ScenarioConfig.model_validate(
            {
                "workflow": "validate",
                "backend": "container",
                "functions": ["word-stats-java"],
                "async_load": True,
            }
        ),
        RoleBindings({"host": host, "stack": RecordingExecutor()}),
        repo_root=checkout,
    )

    plan.run()

    compose = next(spec for spec in host.seen if spec.argv[:2] == ("docker", "compose"))
    assert (
        compose.options.env["NANOFAAS_CONTROL_PLANE_MODULES"]
        == "container-deployment-provider,async-queue"
    )


def test_async_load_builds_an_async_check_for_every_payload_file(
    tmp_path: Path,
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir(parents=True)
    (checkout / "build.gradle").touch()
    (checkout / "settings.gradle").touch()
    function_dir = make_function(checkout, "word-stats", "java")
    payloads = function_dir / "payloads"
    payloads.mkdir()
    (payloads / "happy-path.json").write_text(
        '{"description":"d","input":{"text":"a b","topN":1},'
        '"expected":{"wordCount":2}}',
        encoding="utf-8",
    )
    (payloads / "missing-input.json").write_text(
        '{"description":"d","input":{},"expected":{"error":"missing"}}',
        encoding="utf-8",
    )

    plan = build_validate_plan(
        ScenarioConfig.model_validate(
            {
                "workflow": "validate",
                "backend": "container",
                "functions": ["word-stats-java"],
                "async_load": True,
            }
        ),
        RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
        repo_root=checkout,
    )

    titles = [task.task.title for task in plan.compile().tasks]
    assert "Verify async execution of word-stats-java (happy-path)" in titles
    assert "Verify async execution of word-stats-java (missing-input)" in titles


def test_async_container_scenario_selects_every_json_output_function() -> None:
    config = ScenarioConfig.model_validate(
        yaml.safe_load(
            (
                discover_tool_root() / "scenarios/validate-async-container.yaml"
            ).read_text()
        )
    )

    assert config.backend == "container"
    assert config.async_load is True
    assert set(config.functions) == {
        f"{family}-{runtime}"
        for family in ("word-stats", "json-transform", "roman-numeral")
        for runtime in (
            "exec",
            "go",
            "java",
            "java-lite",
            "javascript",
            "python",
            "rust",
        )
    }


@pytest.mark.nanofaas
def test_validate_plan_resolves_build_from_the_function_catalog() -> None:
    artifact_build = _argv(
        _plan("container"), "Build application artifact: word-stats-java"
    )
    image_build = _argv(_plan("container"), "Build image word-stats-java")

    assert artifact_build[0].endswith("/functions/word-stats/java/gradlew")
    assert artifact_build[1:4] == ("-p", str(Path(artifact_build[0]).parent), "bootJar")
    assert image_build[:2] == ("docker", "build")


@pytest.mark.nanofaas
def test_validate_plan_propagates_resource_requests_and_limits() -> None:
    """Assert the resource requests and limits from the manifest.

    Read off the manifest rather than a compiled task: the register command
    lives inside the function resource's acquire, which is where it belongs.
    """
    config = ScenarioConfig.model_validate(
        {
            "workflow": "validate",
            "backend": "container",
            "functions": ["word-stats-java"],
            "resources": {
                "word-stats-java": {
                    "requests": {"cpu": 0.25, "memoryMiB": 128},
                    "limits": {"cpu": 1.0, "memoryMiB": 512},
                }
            },
        }
    )

    body = (
        sonata_function(resolve_function(config, "word-stats-java")).manifest().json()
    )

    assert '"memoryMiB":128' in body
    assert '"memoryMiB":512' in body


def test_validate_plan_reads_payload_from_the_nanolab_package(
    tmp_path: Path, nanofaas_root: Path
) -> None:
    tool_root = tmp_path / "nanolab"
    payloads = tool_root / "scenarios" / "payloads"
    payloads.mkdir(parents=True)
    (payloads / "word-stats-sample.json").write_text(
        '{"text": "owned by nanolab", "topN": 1}',
        encoding="utf-8",
    )

    plan = build_validate_plan(
        ScenarioConfig(
            workflow="validate",
            backend="container",
            functions=["word-stats-java"],
        ),
        RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
        repo_root=nanofaas_root,
        tool_root=tool_root,
    )

    assert '"text":"owned by nanolab"' in _argv(plan, "Invoke word-stats-java")[-2]


def test_validate_plan_resolves_function_manifest_from_its_repo_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout_a = tmp_path / "checkout-a"
    checkout_b = tmp_path / "checkout-b"
    for checkout, name, image in (
        (checkout_a, "from-checkout-a", "127.0.0.1:5000/from-a"),
        (checkout_b, "from-checkout-b", "127.0.0.1:5000/from-b"),
    ):
        (checkout / "build.gradle").parent.mkdir(parents=True)
        (checkout / "build.gradle").touch()
        (checkout / "settings.gradle").touch()
        make_function(checkout, "word-stats", "java", name=name, image=image)
    monkeypatch.setenv("NANOFAAS_ROOT", str(checkout_b))

    config = ScenarioConfig(
        workflow="validate", backend="container", functions=["word-stats-java"]
    )
    plan = build_validate_plan(
        config,
        RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
        repo_root=checkout_a,
    )
    manifest = (
        sonata_function(
            resolve_function(config, "word-stats-java", source_root=checkout_a)
        )
        .manifest()
        .json()
    )

    assert _argv(plan, "Invoke from-checkout-a")
    assert '"name":"from-checkout-a"' in manifest
    assert '"image":"127.0.0.1:5000/from-a"' in manifest


@pytest.mark.nanofaas
def test_kubernetes_run_installs_the_chart_and_registers_the_service_address() -> None:
    """Run the whole plan, not just its compiled unit list.

    The install and the register only exist inside the resources' acquires, so
    nothing about them is visible in the compiled unit list.
    """
    stack = RecordingExecutor()
    plan = build_validate_plan(
        ScenarioConfig(
            workflow="validate", backend="k8s", functions=["word-stats-java"]
        ),
        RoleBindings({"host": RecordingExecutor(), "stack": stack}),
    )

    plan.run()

    push = stack.argv_for("docker push")
    install = stack.argv_for("helm upgrade")
    # The chart and the image that was actually pushed come from one source.
    assert f"controlPlane.image.repository={push[-1].rsplit(':', 1)[0]}" in install
    # And the registration used the address read from the Service, not a guess.
    assert stack.argv_for("--data")[-1] == "http://10.43.0.7:8080/v1/functions"


@pytest.mark.nanofaas
def test_a_vm_installs_the_chart_of_a_separate_platform_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The bootstrap copies that chart beside the sources, which have none."""
    monkeypatch.setenv("NANOFAAS_PLATFORM_ROOT", str(tmp_path))
    stack = RecordingExecutor()
    plan = build_validate_plan(
        ScenarioConfig(
            workflow="validate", backend="k8s", functions=["word-stats-java"]
        ),
        RoleBindings({"host": RecordingExecutor(), "stack": stack}),
        environment=EnvironmentConfig.model_validate(
            {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
        ),
    )

    plan.run()

    assert "/home/ubuntu/nanolab-helm/nanofaas" in stack.argv_for("helm upgrade")


@pytest.mark.nanofaas
def test_retry_backoff_validation_has_explicit_burst_and_hint_steps() -> None:
    plan = _plan("k8s", retryBackoffBurst=True)
    titles = [task.task.title for task in plan.compile().tasks]
    assert "Replay retry backoff immediate ready and warm bursts" in titles
    assert "Record upstream retry hint attempts" in titles
    assert "Burst the synchronous queue" not in titles


def test_retry_backoff_validation_rejects_other_backends() -> None:
    with pytest.raises(ValueError, match="retry backoff burst requires validate k8s"):
        _plan("container", retryBackoffBurst=True)


@pytest.mark.nanofaas
def test_retry_backoff_settings_have_no_sparse_helm_environment() -> None:
    stack = RecordingExecutor()
    plan = build_validate_plan(
        ScenarioConfig.model_validate(
            {
                "workflow": "validate",
                "backend": "k8s",
                "functions": ["word-stats-java"],
                "retryBackoffBurst": True,
            }
        ),
        RoleBindings({"host": RecordingExecutor(), "stack": stack}),
    )
    plan.run()
    values = dict(
        arg.split("=", 1)
        for arg in stack.argv_for("helm upgrade")
        if arg.startswith("controlPlane.extraEnv[")
    )
    names = {
        int(key.split("[")[1].split("]")[0]): value
        for key, value in values.items()
        if key.endswith(".name")
    }
    assert sorted(names) == list(range(len(names)))
    settings = {
        name: values[f"controlPlane.extraEnv[{index}].value"]
        for index, name in names.items()
    }
    assert settings["SYNC_QUEUE_ADMISSION_ENABLED"] == "false"
    assert settings["SYNC_QUEUE_MAX_DEPTH"] == "512"
    assert settings["SYNC_QUEUE_MAX_QUEUE_WAIT"] == "30s"
    assert settings["LOGGING_LEVEL_IT_UNIMIB_DATAI_NANOFAAS_EXECUTION"] == "DEBUG"
    assert "--validate-candidate" in stack.argv_for("retry_backoff_burst.py")
    assert "--validate-candidate" in stack.argv_for("retry_hint_probe.py")


@pytest.mark.nanofaas
def test_kubernetes_validation_applies_control_plane_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Accepted control-plane resources reach the Helm values, not just the config."""
    from nanolab.plans import validate as validate_plan

    seen: list[dict[str, str]] = []
    real = validate_plan.control_plane_helm_values

    def spy(**kwargs: Any) -> dict[str, str]:
        seen.append(values := real(**kwargs))
        return values

    monkeypatch.setattr(validate_plan, "control_plane_helm_values", spy)
    _plan(
        "k8s",
        resources={
            "control-plane": {
                "requests": {"cpu": 0.5, "memoryMiB": 256},
                "limits": {"memoryMiB": 1024},
            }
        },
    )
    assert len(seen) == 1
    assert seen[0]["controlPlane.resources.requests.memory"] == "256Mi"
    assert seen[0]["controlPlane.resources.limits.memory"] == "1024Mi"


@pytest.mark.nanofaas
@pytest.mark.parametrize("backend", ["container", "containerd"])
def test_validation_refuses_control_plane_resources_it_cannot_apply(
    backend: str,
) -> None:
    with pytest.raises(ValueError, match="control-plane resources"):
        _plan(backend, resources={"control-plane": {"limits": {"memoryMiB": 512}}})
