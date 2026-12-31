import contextlib
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from sonata_engine import Steps
from sonata_tasks.command import CommandTask
from sonata_tasks.execution.bindings import RoleBindings, RoleBoundCommandTaskExecutor
from sonata_tasks.shell import SubprocessShell
from sonata_tasks.tasks.models import CommandTaskSpec, TaskResult

from nanolab.config.environment import EnvironmentConfig
from nanolab.config.scenario import ScenarioConfig
from nanolab.plans.loadtest import (
    _recipe_container_platform,
    _resolve_script_and_summary,
    build_loadtest_plan,
    prepare_run_directory_argv,
)
from nanolab.plans.validate import recipe_run_tag
from nanolab.tasks.loadtest.models import TimeWindow
from nanolab.tasks.recipes.validation import RecipeImageCheckTask
from nanolab.workspace.paths import bundled_assets_root, discover_tool_root
from tests.catalog_fixture import make_function
from tests.cli_responses import registration_stdout

CONTROL_PLANE_LOG = "InternalScaler starting with poll interval 5000ms\n"


@dataclass
class RecordingExecutor:
    seen: list[CommandTaskSpec] = field(default_factory=list)

    def binding_key(self, role: str) -> str:
        return f"test-recording:{role}"

    def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
        self.seen.append(task)
        # The platform half resolves the control plane's address before anything
        # can register against it.
        argv = " ".join(task.argv)
        stdout = "10.43.0.7" if "get service control-plane" in argv else ""
        if "logs deploy/nanofaas-control-plane" in argv or " control-log " in argv:
            stdout = CONTROL_PLANE_LOG
        stdout = registration_stdout(task.argv) or stdout
        return TaskResult(
            task_id=task.task_id, status="passed", return_code=0, stdout=stdout
        )


class NoopPrometheus:
    """Return one point for every query, whatever the expression.

    The snapshot treats a required query with no data as a failure, which is
    right in production and useless in a unit test.
    """

    def query_range(
        self, expr: str, window: TimeWindow, step_seconds: int = 5
    ) -> list[dict[str, float | str]]:
        del expr, window, step_seconds
        return [{"timestamp": 0.0, "value": 1.0}]


@dataclass
class FakeFetcher:
    """Record every fetch the plan asks for.

    The tests used to pass a bare `object()` because nothing ever called it. The
    load steps only exist inside the composite now, so they have to run.
    """

    fetched: list[tuple[str, Path]] = field(default_factory=list)

    def fetch_from(self, remote: str, local: Path) -> None:
        self.fetched.append((remote, local))


@pytest.fixture(autouse=True)
def _no_real_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the autoscaling verifier's real waits.

    It polls for real: a 90s settle plus 2x24 polls at 5s, and these tests now
    run the workflow rather than inspecting it, so without this the file takes
    six and a half minutes to assert on argv.
    """
    monkeypatch.setattr(
        "nanolab.tasks.loadtest.autoscaling.time.sleep", lambda _seconds: None
    )


SCENARIO = ScenarioConfig(workflow="loadtest", functions=["word-stats-java"])
CONTAINER_SCENARIO = ScenarioConfig(
    workflow="loadtest",
    backend="container",
    functions=["word-stats-java"],
    autoscaling=True,
)


@pytest.mark.parametrize("explicit_directory", [False, True])
def test_event_ledgers_survive_preparation_of_the_next_attempt(
    tmp_path, explicit_directory
):
    environment = EnvironmentConfig.model_validate(
        {"provider": "external", "roles": {"stack": {"host": "stack.example"}}}
    )
    home = Path(environment.target("stack").remote_home)
    remote_run_dir = (
        home / "nanofaas-release/v1.2.3/benchmarks/run-1"
        if explicit_directory
        else None
    )
    summaries = []
    for attempt in ("1", "2"):
        _, summary = _resolve_script_and_summary(
            SCENARIO,
            environment,
            remote=True,
            dedicated=False,
            remote_run_dir=remote_run_dir,
            run_dir=tmp_path / "attempts" / attempt,
        )
        # Run the remote command on a local stand-in for the VM filesystem.
        summaries.append(tmp_path / "remote" / summary.relative_to(home))
    first, second = summaries
    first.parent.mkdir(parents=True)
    previous = first.with_name("k6-events.jsonl")
    previous.write_text('{"t":"send","id":"unrecovered"}\n')
    result = SubprocessShell().run(
        list(
            prepare_run_directory_argv(
                second, remote=True, events_path=second.with_name("k6-events.jsonl")
            )
        )
    )

    assert result.return_code == 0, result.stderr
    assert previous.read_text() == '{"t":"send","id":"unrecovered"}\n'
    assert second.parent.is_dir()


@pytest.mark.parametrize("generator_fails", [True, False])
def test_remote_plan_recovers_events_before_a_run_or_summary_error(
    tmp_path, generator_fails
):
    source = tmp_path / "source"
    make_function(source, "word-stats", "java")
    remote_files: dict[str, str] = {}
    ledger = '{"t":"send","id":"in-flight"}\n'

    class Executor(RecordingExecutor):
        def run(self, task, *, dry_run=False):
            if task.argv[:2] == ("k6", "run"):
                self.seen.append(task)
                remote_files[task.options.env["K6_CONSOLE_OUTPUT"]] = ledger
                return TaskResult(
                    task_id=task.task_id,
                    status="failed" if generator_fails else "passed",
                    return_code=137 if generator_fails else 0,
                    stderr="k6 killed" if generator_fails else "",
                )
            return super().run(task, dry_run=dry_run)

    class Fetcher:
        def fetch_from(self, remote, local):
            if remote not in remote_files:
                raise FileNotFoundError("summary unavailable")
            (local / Path(remote).name).write_text(remote_files[remote])

    executor = Executor()
    attempt = tmp_path / "attempts/1"
    workflow = build_loadtest_plan(
        SCENARIO,
        EnvironmentConfig.model_validate(
            {"provider": "external", "roles": {"stack": {"host": "stack.example"}}}
        ),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=attempt,
        repo_root=source,
        prebuilt_control_plane_image="registry/control-plane:test",
        prebuilt_function_images={"word-stats-java": "registry/function:test"},
        fetcher=Fetcher(),
        k6_events=True,
    )

    with pytest.raises(
        RuntimeError if generator_fails else FileNotFoundError,
        match="k6 killed" if generator_fails else "summary unavailable",
    ):
        workflow.run()

    assert (attempt / "k6-events.jsonl").read_text() == ledger


def test_recipe_container_platform_rejects_missing_profile(tmp_path: Path) -> None:
    executor = RecordingExecutor()
    bindings = RoleBindings({"host": executor})
    with pytest.raises(ValueError, match="recipe profile"):
        _recipe_container_platform(
            CONTAINER_SCENARIO,
            executor=RoleBoundCommandTaskExecutor(bindings),
            root=tmp_path,
            run_dir=tmp_path / "run",
            functions=(),
            additional_modules=(),
        )


@pytest.mark.nanofaas
def test_containerd_loadtest_starts_rootless_runtime_without_compose(
    tmp_path: Path,
) -> None:
    executor = RecordingExecutor()
    plan = build_loadtest_plan(
        ScenarioConfig(
            workflow="loadtest",
            backend="containerd",
            functions=["word-stats-java"],
            autoscaling=True,
        ),
        EnvironmentConfig.model_validate(
            {
                "provider": "multipass",
                "roles": {"stack": {"name": "rootless-stack"}},
                "containerdMavenRepository": "/tmp/test-containerd-maven",
            }
        ),
        RoleBindings({"host": executor, "stack": executor, "loadgen": executor}),
        control_plane_url="http://127.0.0.1:8080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
    )

    titles = [task.task.title for task in plan.compile().tasks]
    assert "Acquire rootless containerd test registry" in titles
    assert "Acquire rootless Prometheus" in titles
    assert "Acquire rootless containerd test runtime" in titles
    assert "Run the load test" in titles
    assert not any("Docker Compose" in title for title in titles)
    build = next(
        task.task.argv
        for task in plan.compile().tasks
        if isinstance(task.task, CommandTask)
        and task.task.title == "Build control plane"
    )
    assert not callable(build)
    assert "-PcontainerdMavenLocal=true" in build
    assert any(
        arg.startswith("-Dmaven.repo.local=/home/ubuntu/nanolab-containerd-maven-")
        for arg in build
    )


@pytest.mark.nanofaas
def test_containerd_loadtest_reads_the_control_plane_log_from_its_user_unit(
    tmp_path: Path,
) -> None:
    # The rootless control plane is a systemd user unit, not a Kubernetes
    # deployment: asking kubectl failed every containerd load test at the end.
    executor = RecordingExecutor()
    plan = build_loadtest_plan(
        ScenarioConfig(
            workflow="loadtest", backend="containerd", functions=["word-stats-java"]
        ),
        EnvironmentConfig.model_validate(
            {
                "provider": "multipass",
                "roles": {"stack": {"name": "rootless-stack"}},
                "containerdMavenRepository": "/tmp/test-containerd-maven",
            }
        ),
        RoleBindings({"host": executor, "stack": executor, "loadgen": executor}),
        control_plane_url="http://127.0.0.1:8080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
    )

    commands = _run(plan, executor)

    assert not any("kubectl" in command for command in commands)
    assert any(" control-log " in command for command in commands)
    assert (tmp_path / "control-plane.log").read_text() == CONTROL_PLANE_LOG


@pytest.mark.nanofaas
def test_containerd_loadtest_runs_the_control_plane_on_the_advanced_profile(
    tmp_path: Path,
) -> None:
    # Helm sets it on k8s. Without it the thresholds found 30 required series
    # missing, from process_uptime_seconds to the JVM and Netty gauges.
    executor = RecordingExecutor()
    plan = build_loadtest_plan(
        ScenarioConfig(
            workflow="loadtest", backend="containerd", functions=["word-stats-java"]
        ),
        EnvironmentConfig.model_validate(
            {
                "provider": "multipass",
                "roles": {"stack": {"name": "rootless-stack"}},
                "containerdMavenRepository": "/tmp/test-containerd-maven",
            }
        ),
        RoleBindings({"host": executor, "stack": executor, "loadgen": executor}),
        control_plane_url="http://127.0.0.1:8080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
    )

    start = next(
        command for command in _run(plan, executor) if " control-start " in command
    )
    assert start.startswith("env NANOFAAS_PLATFORM_ROOT=")
    assert " NANOFAAS_METRICS_PROFILE=advanced bash " in start


@pytest.mark.nanofaas
def test_containerd_co_tenancy_passes_core_count_and_budget(tmp_path: Path) -> None:
    executor = RecordingExecutor()
    plan = build_loadtest_plan(
        ScenarioConfig(
            workflow="loadtest",
            backend="containerd",
            functions=["word-stats-java", "word-stats-java-lite"],
            concurrencyControl=True,
            concurrencyMode="BUDGETED",
        ),
        EnvironmentConfig.model_validate(
            {
                "provider": "multipass",
                "roles": {"stack": {"name": "rootless-stack"}},
                "containerdMavenRepository": "/tmp/test-containerd-maven",
            }
        ),
        RoleBindings({"host": executor, "stack": executor, "loadgen": executor}),
        control_plane_url="http://127.0.0.1:8080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
    )

    commands = _run(plan, executor)
    assert any(
        "control-start" in command and command.endswith(" 4 12") for command in commands
    )


# Twelve, not eighteen: the eight steps of the load itself are one composite,
# because none of them can run without what the run before it produced.
DEFAULT_TASK_IDS = [
    "001.check-kubectl-is-usable",
    "002.build-control-plane",
    "003.build-image-127-0-0-1-5000-nanofaas-control-plane",
    "004.push-image-127-0-0-1-5000-nanofaas-control-plane",
    "005.build-application-artifact-word-stats-java",
    "006.build-image-word-stats-java",
    "007.push-image-127-0-0-1-5000-nanofaas-java-word-stats-e2e",
    "008.acquire-helm-release-nanofaas",
    "009.acquire-word-stats-java",
    "010.run-the-load-test",
    "011.release-word-stats-java",
    "012.release-helm-release-nanofaas",
]


def _ids(workflow) -> list[str]:  # pyright: ignore[reportMissingParameterType]
    return [task.task_id for task in workflow.compile().tasks]


def _is_register(command: str) -> bool:
    """Tell the registration POST from the lookup that precedes it."""
    return "/v1/functions" in command and "--data" in command


def _run(workflow, executor: "RecordingExecutor") -> list[str]:  # pyright: ignore[reportMissingParameterType]
    """Run it and return the joined argv of every command that reached the executor.

    The load steps live inside a composite, so nothing about them shows up in the
    compiled unit list — only running reveals what they did.
    """
    with contextlib.suppress(Exception):
        workflow.run()
    return [" ".join(spec.argv) for spec in executor.seen]


@pytest.mark.nanofaas
@pytest.mark.parametrize(
    ("environment", "expected_role", "fetches"),
    [
        (EnvironmentConfig(provider="local"), "stack", False),
        (
            EnvironmentConfig.model_validate(
                {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
            ),
            "stack",
            True,
        ),
        (
            EnvironmentConfig.model_validate(
                {
                    "provider": "external",
                    "roles": {
                        "stack": {"host": "stack.example"},
                        "loadgen": {"host": "load.example"},
                    },
                }
            ),
            "loadgen",
            True,
        ),
        (
            EnvironmentConfig.model_validate(
                {
                    "provider": "azure",
                    "azure": {"resource_group": "rg", "location": "westeurope"},
                    "roles": {"stack": {"name": "s"}, "loadgen": {"name": "l"}},
                }
            ),
            "loadgen",
            True,
        ),
        (
            EnvironmentConfig.model_validate(
                {
                    "provider": "proxmox",
                    "proxmox": {"host": "pve", "node": "pve1"},
                    "roles": {"stack": {"name": "s"}, "loadgen": {"name": "l"}},
                }
            ),
            "loadgen",
            True,
        ),
    ],
)
def test_provider_contract_selects_role_and_result_transport(
    tmp_path: Path,
    environment: EnvironmentConfig,
    expected_role: str,
    fetches: bool,
) -> None:
    executor = RecordingExecutor()
    workflow = build_loadtest_plan(
        SCENARIO,
        environment,
        RoleBindings({"host": executor, "stack": executor, "loadgen": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher() if fetches else None,
    )

    _ = _run(workflow, executor)
    preflight = next(spec for spec in executor.seen if spec.argv == ("k6", "version"))
    assert preflight.execution_role == expected_role


@pytest.mark.nanofaas
def test_loadtest_defaults_preserve_task_ids_byte_for_byte(tmp_path: Path) -> None:
    executor = RecordingExecutor()

    workflow = build_loadtest_plan(
        SCENARIO,
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
    )

    assert _ids(workflow) == DEFAULT_TASK_IDS


def test_container_loadtest_uses_compose_without_kubernetes(
    tmp_path: Path, nanofaas_root: Path
) -> None:
    executor = RecordingExecutor()

    workflow = build_loadtest_plan(
        CONTAINER_SCENARIO,
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://127.0.0.1:8080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        repo_root=nanofaas_root,
    )

    assert _ids(workflow) == [
        "001.acquire-compose-endpoints-on-test-recording-host",
        "002.acquire-local-registry",
        "003.acquire-docker-compose-project-nanofaas-loadtest",
        "004.build-application-artifact-word-stats-java",
        "005.build-image-word-stats-java",
        "006.push-image-127-0-0-1-5000-nanofaas-java-word-stats-e2e",
        "007.acquire-word-stats-java",
        "008.run-the-load-test",
        "009.release-word-stats-java",
        "010.release-docker-compose-project-nanofaas-loadtest",
        "011.release-local-registry",
        "012.release-compose-endpoints-on-test-recording-host",
    ]


def test_container_recipe_loadtest_publishes_once_and_checks_images(
    tmp_path: Path, nanofaas_root: Path
) -> None:
    profile = discover_tool_root() / "recipes/loadtest-container-jvm.yaml"
    config = ScenarioConfig.model_validate(
        {
            "workflow": "loadtest",
            "backend": "container",
            "autoscaling": True,
            "functions": ["word-stats-java"],
            "recipeProfile": str(profile),
        }
    )
    executor = RecordingExecutor()

    workflow = build_loadtest_plan(
        config,
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://127.0.0.1:8080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path / "run",
        repo_root=nanofaas_root,
    )

    titles = [unit.task.title for unit in workflow.compile().tasks]
    assert titles[:4] == [
        "Acquire Compose endpoints on test-recording:host",
        "Acquire local registry",
        "Publish recipe loadtest-container-jvm.yaml",
        "Acquire Docker Compose project nanofaas-loadtest from recipe",
    ]
    assert any("from recipe" in title and "Compose" in title for title in titles)
    assert "Verify recipe build metadata" in titles
    assert "Verify recipe control-plane image" in titles
    check = next(
        unit.task
        for unit in workflow.compile().tasks
        if isinstance(unit.task, RecipeImageCheckTask)
    )
    assert (check.cwd / check.project.file).is_file()
    assert "Verify recipe image of word-stats-java" not in titles
    assert "Run the load test" in titles
    load = next(
        unit.task
        for unit in workflow.compile().tasks
        if unit.task.title == "Run the load test"
    )
    assert isinstance(load, Steps)
    nested_titles = [step.title for step in load._steps]
    assert nested_titles.index("Run k6") < nested_titles.index(
        "Verify recipe image of word-stats-java"
    )
    assert nested_titles.index("Verify recipe image of word-stats-java") < (
        nested_titles.index("Capture Prometheus snapshot")
    )
    assert titles.index("Verify recipe build metadata") < titles.index(
        "Run the load test"
    )
    assert titles.index("Verify recipe control-plane image") < titles.index(
        "Run the load test"
    )
    assert not any(
        title.startswith("Build ") or title.startswith("Push ") for title in titles
    )
    assert not (tmp_path / "run/recipe").exists()


def test_container_loadtest_rejects_remote_environment(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="requires a local environment"):
        build_loadtest_plan(
            CONTAINER_SCENARIO,
            EnvironmentConfig.model_validate(
                {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
            ),
            RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
            control_plane_url="http://127.0.0.1:8080",
            prometheus_client=NoopPrometheus(),
            run_dir=tmp_path,
        )


def test_scale_to_zero_scenario_rejects_an_environment_without_the_feature_gate(
    tmp_path: Path,
) -> None:
    # hpaScaleToZero asks for an HPA with minReplicas 0, which the API server
    # rejects unless k3s was provisioned with feature-gates=HPAScaleToZero=true -
    # and that gate comes from the environment role, not the scenario. Paired
    # wrongly, the run got as far as registering the function and died on an
    # opaque 500 retried eleven times.
    with pytest.raises(ValueError, match="HPAScaleToZero"):
        build_loadtest_plan(
            ScenarioConfig(
                workflow="loadtest",
                backend="k8s",
                functions=["word-stats-java"],
                autoscaling=True,
                autoscalingStrategy="HPA",
                hpaScaleToZero=True,
            ),
            EnvironmentConfig.model_validate(
                {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
            ),
            RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
            control_plane_url="http://127.0.0.1:8080",
            prometheus_client=NoopPrometheus(),
            run_dir=tmp_path,
        )


@pytest.mark.nanofaas
def test_scale_to_zero_scenario_accepts_an_environment_that_provides_the_gate(
    tmp_path: Path,
) -> None:
    plan = build_loadtest_plan(
        ScenarioConfig(
            workflow="loadtest",
            backend="k8s",
            functions=["word-stats-java"],
            autoscaling=True,
            autoscalingStrategy="HPA",
            hpaScaleToZero=True,
        ),
        EnvironmentConfig.model_validate(
            {
                "provider": "multipass",
                "roles": {"stack": {"name": "stack", "hpaScaleToZero": True}},
            }
        ),
        RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
        control_plane_url="http://127.0.0.1:8080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
    )

    assert plan is not None


@pytest.mark.nanofaas
def test_dedicated_loadgen_uses_the_staged_nanolab_k6_asset(tmp_path: Path) -> None:
    executor = RecordingExecutor()
    environment = EnvironmentConfig.model_validate(
        {
            "provider": "external",
            "roles": {
                "stack": {"host": "stack.example"},
                "loadgen": {"host": "load.example"},
            },
        }
    )
    workflow = build_loadtest_plan(
        SCENARIO,
        environment,
        RoleBindings({"host": executor, "stack": executor, "loadgen": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
    )

    k6 = next(
        command for command in _run(workflow, executor) if command.startswith("k6 run")
    )
    assert "/home/ubuntu/nanolab-assets/k6/two-vm-function-invoke.js" in k6


@pytest.mark.nanofaas
def test_explicit_remote_run_directory_is_cleaned_before_k6(tmp_path: Path) -> None:
    executor = RecordingExecutor()
    fetcher = FakeFetcher()
    remote_run_dir = Path("/home/ubuntu/nanofaas-release/v1.2.3/benchmarks/run-1")
    workflow = build_loadtest_plan(
        SCENARIO,
        EnvironmentConfig.model_validate(
            {
                "provider": "external",
                "roles": {
                    "stack": {"host": "stack.example"},
                    "loadgen": {"host": "load.example"},
                },
            }
        ),
        RoleBindings({"host": executor, "stack": executor, "loadgen": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        remote_run_dir=remote_run_dir,
        fetcher=fetcher,
    )

    commands = _run(workflow, executor)
    cleanup = next(
        index for index, command in enumerate(commands) if "rm -rf --" in command
    )
    k6 = next(
        index for index, command in enumerate(commands) if command.startswith("k6 run")
    )

    assert cleanup < k6
    output = remote_run_dir / recipe_run_tag(tmp_path)
    assert str(output) in commands[cleanup]
    assert str(output / "k6-summary.json") in commands[k6]
    # Only k6's summary is fetched. The control-plane log used to be scp'd as
    # well, from the loadgen, while kubectl had written it on the stack VM under
    # a path only the loadgen has - so it was never there to fetch.
    assert fetcher.fetched == [(str(output / "k6-summary.json"), tmp_path)]

    # It is the only place four different reasons for an autoscaler that never ran
    # are distinguishable, so it still has to arrive - captured, not transferred.
    logs = next(
        command
        for command in commands
        if "logs deploy/nanofaas-control-plane" in command
    )
    assert ">" not in logs, "a redirect writes the log on whichever host kubectl ran on"
    assert (tmp_path / "control-plane.log").read_text() == CONTROL_PLANE_LOG


@pytest.mark.nanofaas
@pytest.mark.parametrize(
    "remote_run_dir",
    [
        Path("/run-1"),
        Path("/home/ubuntu/nanofaas-release/v1.2.3/benchmarks/../run-1"),
        Path("/tmp/nanofaas-release/v1.2.3/benchmarks/run-1"),
        Path("/home/ubuntu/nanofaas-release/v1.2.3"),
        Path("/home/ubuntu/nanofaas-release/benchmarks/run-1"),
    ],
)
def test_remote_cleanup_rejects_paths_outside_release_benchmark_run(
    tmp_path: Path, remote_run_dir: Path
) -> None:
    with pytest.raises(ValueError, match="run-N child"):
        build_loadtest_plan(
            SCENARIO,
            EnvironmentConfig.model_validate(
                {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
            ),
            RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
            control_plane_url="http://stack:30080",
            prometheus_client=NoopPrometheus(),
            run_dir=tmp_path,
            remote_run_dir=remote_run_dir,
            fetcher=FakeFetcher(),
        )


@pytest.mark.nanofaas
def test_a_remote_run_dir_must_be_an_absolute_run_child(tmp_path: Path) -> None:
    """Validate the remote run directory by shape.

    A relative one is refused with a message about the directory, not a type
    error about a boolean.
    """
    executor = RecordingExecutor()

    with pytest.raises(ValueError, match="absolute run-N child"):
        build_loadtest_plan(
            SCENARIO,
            EnvironmentConfig.model_validate(
                {
                    "provider": "multipass",
                    "roles": {"stack": {"name": "nanofaas-stack"}},
                }
            ),
            RoleBindings({"host": executor, "stack": executor}),
            control_plane_url="http://stack:30080",
            prometheus_client=NoopPrometheus(),
            run_dir=tmp_path,
            remote_run_dir=Path("nanofaas-release/v1/benchmarks/run-1"),
        )


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        ("cycle", "--stage 15s:1 --stage 30s:3"),
        ("quick", "--stage 5s:3 --stage 15s:8 --stage 15s:12 --stage 5s:0"),
    ],
)
def test_local_loadtest_reads_k6_script_from_the_nanolab_package(
    tmp_path: Path, nanofaas_root: Path, profile: str, expected: str
) -> None:
    tool_root = tmp_path / "nanolab"
    executor = RecordingExecutor()
    workflow = build_loadtest_plan(
        ScenarioConfig.model_validate(
            {
                "workflow": "loadtest",
                "functions": ["word-stats-java"],
                "loadProfile": profile,
            }
        ),
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path / "run",
        repo_root=nanofaas_root,
        tool_root=tool_root,
    )

    k6 = next(
        command for command in _run(workflow, executor) if command.startswith("k6 run")
    )
    assert expected in k6
    assert str(bundled_assets_root() / "k6/two-vm-function-invoke.js") in k6


@pytest.mark.nanofaas
def test_loadtest_plan_deploys_exact_prebuilt_images(tmp_path: Path) -> None:
    executor = RecordingExecutor()
    control_plane_image = "localhost:5000/nanofaas/control-plane:v0.18.0-amd64-native"
    function_image = "localhost:5000/nanofaas/java-word-stats:v0.18.0-amd64-native"

    workflow = build_loadtest_plan(
        SCENARIO,
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        prebuilt_control_plane_image=control_plane_image,
        prebuilt_function_images={"word-stats-java": function_image},
    )

    assert not [unit for unit in _ids(workflow) if "build" in unit or "push" in unit]

    commands = _run(workflow, executor)
    install = next(command for command in commands if "helm upgrade" in command)
    assert (
        "controlPlane.image.repository=localhost:5000/nanofaas/control-plane" in install
    )
    assert "controlPlane.image.tag=v0.18.0-amd64-native" in install
    register = next(command for command in commands if _is_register(command))
    assert function_image in register


@pytest.mark.nanofaas
def test_a_loadtest_marks_its_function_in_the_ledger_before_registering(
    tmp_path: Path,
) -> None:
    """The release resumes a crashed benchmark; the marker is what owns it then."""
    ledger = tmp_path / "owned-functions"
    marked_at_register: list[bool] = []

    class LedgerProbe(RecordingExecutor):
        def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
            if _is_register(" ".join(task.argv)):
                marked_at_register.append((ledger / "word-stats-java").is_file())
            return super().run(task, dry_run=dry_run)

    executor = LedgerProbe()
    workflow = build_loadtest_plan(
        SCENARIO,
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path / "run",
        prebuilt_control_plane_image="localhost:5000/nanofaas/control-plane:v1",
        prebuilt_function_images={"word-stats-java": "localhost:5000/fn:v1"},
        function_ledger=ledger,
    )

    _run(workflow, executor)

    assert marked_at_register == [True]


@pytest.mark.nanofaas
def test_remote_prebuilt_loadtest_uses_the_staged_chart_path(tmp_path: Path) -> None:
    executor = RecordingExecutor()
    staged_source = Path("/home/azureuser/nanofaas-release/v0.18.3/source")

    workflow = build_loadtest_plan(
        SCENARIO,
        EnvironmentConfig.model_validate(
            {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
        ),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
        prebuilt_control_plane_image="localhost:5000/nanofaas/control-plane:v0.18.3-amd64",
        prebuilt_function_images={
            "word-stats-java": "localhost:5000/nanofaas/java-word-stats:v0.18.3-amd64"
        },
        remote_repo_root=staged_source,
    )

    install = next(
        command for command in _run(workflow, executor) if "helm upgrade" in command
    )
    assert str(staged_source / "deploy/helm/nanofaas") in install


@pytest.mark.nanofaas
def test_a_prebuilt_control_plane_still_lets_the_functions_be_built(
    tmp_path: Path,
) -> None:
    """The two halves are independent, and the container backend depends on that.

    There the control plane validates a function image by pulling it from the run's own
    registry, so functions declared prebuilt but never pushed leave that registry empty
    and every registration fails with a 503. Naming a control-plane image must therefore
    not imply that the functions already exist somewhere.
    """
    executor = RecordingExecutor()

    plan = build_loadtest_plan(
        SCENARIO,
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        prebuilt_control_plane_image="localhost:5000/control-plane:v0.18.0",
    )

    assert plan is not None


@pytest.mark.nanofaas
def test_prebuilt_loadtest_reports_missing_selected_function_images(
    tmp_path: Path,
) -> None:
    executor = RecordingExecutor()

    with pytest.raises(
        ValueError,
        match="missing prebuilt function images: word-stats-java",
    ):
        build_loadtest_plan(
            SCENARIO,
            EnvironmentConfig(provider="local"),
            RoleBindings({"host": executor, "stack": executor}),
            control_plane_url="http://stack:30080",
            prometheus_client=NoopPrometheus(),
            run_dir=tmp_path,
            prebuilt_control_plane_image="localhost:5000/control-plane:v0.18.0",
            prebuilt_function_images={},
        )


@pytest.mark.nanofaas
def test_loadtest_plan_owns_stack_registration_and_cleanup(tmp_path: Path) -> None:
    executor = RecordingExecutor()

    workflow = build_loadtest_plan(
        SCENARIO,
        EnvironmentConfig.model_validate(
            {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
        ),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
    )

    ids = _ids(workflow)
    assert ids.index("008.acquire-helm-release-nanofaas") < ids.index(
        "009.acquire-word-stats-java"
    )
    assert ids.index("009.acquire-word-stats-java") < ids.index("010.run-the-load-test")
    # The teardown is compiled in, in reverse, rather than a list the caller runs.
    assert ids[-2:] == [
        "011.release-word-stats-java",
        "012.release-helm-release-nanofaas",
    ]


@pytest.mark.nanofaas
@pytest.mark.parametrize("backend", ["containerd", "k8s"])
def test_loadtest_asks_what_the_function_used(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The provider was not among the modules a load test asks about, so the
    # first real k3s run collected neither CPU nor memory, and said nothing.
    asked: list[str] = []

    def record(self: NoopPrometheus, expr: str, *_: object, **__: object):
        asked.append(expr)
        return [{"timestamp": 0.0, "value": 1.0}]

    monkeypatch.setattr(NoopPrometheus, "query_range", record)
    executor = RecordingExecutor()
    environment = {
        "provider": "multipass",
        "roles": {"stack": {"name": "stack"}},
        "containerdMavenRepository": "/tmp/test-containerd-maven",
    }

    _run(
        build_loadtest_plan(
            ScenarioConfig.model_validate(
                {
                    "workflow": "loadtest",
                    "backend": backend,
                    "functions": ["word-stats-java"],
                }
            ),
            EnvironmentConfig.model_validate(environment),
            RoleBindings({"host": executor, "stack": executor, "loadgen": executor}),
            control_plane_url="http://127.0.0.1:8080",
            prometheus_client=NoopPrometheus(),
            run_dir=tmp_path,
            fetcher=FakeFetcher(),
        ),
        executor,
    )

    assert 'function_cpu_seconds_total{function="word-stats-java"}' in asked
    assert 'function_memory_working_set_bytes{function="word-stats-java"} >= 0' in asked


@pytest.mark.nanofaas
def test_loadtest_plan_enables_advanced_metrics(tmp_path: Path) -> None:
    executor = RecordingExecutor()

    workflow = build_loadtest_plan(
        SCENARIO,
        EnvironmentConfig.model_validate(
            {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
        ),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
    )

    install = next(
        command for command in _run(workflow, executor) if "helm upgrade" in command
    )
    assert "NANOFAAS_METRICS_PROFILE" in install
    assert "advanced" in install
    # The control plane reads the usage of functions from the kubelets.
    assert "rbac.nodeMetrics=true" in install
    # NodePort too: the load generator reaches the control plane from outside.
    assert "controlPlane.service.type=NodePort" in install


@pytest.mark.nanofaas
def test_autoscaling_loadtest_builds_registers_and_observes_scaler(
    tmp_path: Path,
) -> None:
    executor = RecordingExecutor()
    config = ScenarioConfig(
        workflow="loadtest", functions=["word-stats-java"], autoscaling=True
    )

    workflow = build_loadtest_plan(
        config,
        EnvironmentConfig.model_validate(
            {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
        ),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
    )

    commands = _run(workflow, executor)
    build = next(command for command in commands if "gradlew" in command)
    register = next(command for command in commands if _is_register(command))
    k6 = next(command for command in commands if command.startswith("k6 run"))

    assert (
        "-PcontrolPlaneModules=k8s-deployment-provider,autoscaler,async-queue" in build
    )
    for expected in (
        "scalingConfig",
        "INTERNAL",
        "timeoutMs",
        "30000",
        "queueSize",
        "100",
    ):
        assert expected in register
    assert "autoscaling.js" in k6
    # The autoscaling profile ramps up and back down, so the scaler has something
    # to scale down from.
    for stage in ("10s:10", "20s:20", "90s:20", "10s:0"):
        assert stage in k6
    # The verification is a step of the composite, not a unit of its own: it
    # needs the samples the watcher took while k6 ran.
    assert any("get deployment" in command for command in commands)


@pytest.mark.nanofaas
def test_hpa_autoscaling_loadtest_enables_adapter_and_keeps_one_replica(
    tmp_path: Path,
) -> None:
    executor = RecordingExecutor()
    config = ScenarioConfig.model_validate(
        {
            "workflow": "loadtest",
            "backend": "k8s",
            "functions": ["word-stats-java"],
            "autoscaling": True,
            "autoscalingStrategy": "HPA",
        }
    )

    workflow = build_loadtest_plan(
        config,
        EnvironmentConfig.model_validate(
            {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
        ),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
    )

    commands = _run(workflow, executor)
    install = next(command for command in commands if "helm upgrade" in command)
    register = next(command for command in commands if _is_register(command))

    assert "hpa-metrics-adapter.enabled=true" in install
    assert "hpa-metrics-adapter.metricsRelistInterval=10s" in install
    assert '"strategy":"HPA"' in register
    assert '"minReplicas":1' in register
    assert '"type":"rps"' in register
    assert '"target":"100"' in register
    assert any("get hpa fn-word-stats-java" in command for command in commands)
    assert any(
        "external.metrics.k8s.io" in command and "nanofaas_rps" in command
        for command in commands
    )
    assert any(
        "actuator/prometheus" in command
        and "api/v1/query?query=function_dispatch_total" in command
        for command in commands
    )


@pytest.mark.nanofaas
def test_hpa_scale_to_zero_loadtest_registers_a_zero_replica_floor(
    tmp_path: Path,
) -> None:
    executor = RecordingExecutor()
    config = ScenarioConfig.model_validate(
        {
            "workflow": "loadtest",
            "backend": "k8s",
            "functions": ["word-stats-java"],
            "autoscaling": True,
            "autoscalingStrategy": "HPA",
            "hpaScaleToZero": True,
        }
    )

    workflow = build_loadtest_plan(
        config,
        EnvironmentConfig.model_validate(
            # The gate has to be on the environment too: a zero floor without it is
            # the pairing _validate_loadtest now refuses.
            {
                "provider": "multipass",
                "roles": {"stack": {"name": "stack", "hpaScaleToZero": True}},
            }
        ),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
    )

    commands = _run(workflow, executor)
    register = next(command for command in commands if _is_register(command))

    assert '"strategy":"HPA"' in register
    assert '"minReplicas":0' in register


@pytest.mark.nanofaas
def test_autoscaling_loadtest_rejects_nonzero_initial_replicas_before_k6(
    tmp_path: Path,
) -> None:
    @dataclass
    class NonZeroReplicaExecutor(RecordingExecutor):
        def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
            self.seen.append(task)
            command = " ".join(task.argv)
            stdout = (
                "1"
                if "{.spec.replicas}" in command
                else "10.43.0.7"
                if "get service control-plane" in command
                else ""
            )
            return TaskResult(
                task_id=task.task_id, status="passed", return_code=0, stdout=stdout
            )

    executor = NonZeroReplicaExecutor()
    workflow = build_loadtest_plan(
        ScenarioConfig(
            workflow="loadtest", functions=["word-stats-java"], autoscaling=True
        ),
        EnvironmentConfig.model_validate(
            {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
        ),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
    )

    commands = _run(workflow, executor)

    assert not any(command.startswith("k6 run") for command in commands)


@pytest.mark.nanofaas
def test_internal_autoscaling_waits_for_the_park_at_zero_it_configures(
    tmp_path: Path,
) -> None:
    """The INTERNAL strategy gets a replica floor of 0 and must wait for it.

    Without the wait the load starts against a function that was never parked, so
    the wake-from-zero path goes unexercised and the run proves less than it looks
    like it proves.
    """
    executor = RecordingExecutor()
    config = ScenarioConfig.model_validate(
        {
            "workflow": "loadtest",
            "backend": "k8s",
            "functions": ["word-stats-java"],
            "autoscaling": True,
        }
    )

    workflow = build_loadtest_plan(
        config,
        EnvironmentConfig.model_validate(
            {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
        ),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://stack:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        fetcher=FakeFetcher(),
    )

    commands = _run(workflow, executor)
    register = next(command for command in commands if _is_register(command))

    assert '"strategy":"INTERNAL"' in register
    assert '"minReplicas":0' in register
    # This exact string lives only in the park step; `spec.replicas` alone also
    # matches the replica probe that runs during verification, so asserting on it
    # would pass with the wait removed.
    assert any("function never parked at zero" in command for command in commands), (
        "the INTERNAL run must wait for the function to park at zero"
    )
    # No HPA object exists on this path, so nothing may wait on its external metric.
    assert not any("external.metrics.k8s.io" in command for command in commands)
    assert not any("describe hpa" in command for command in commands)


def test_completion_collection_checks_management_port_before_k6(
    tmp_path, nanofaas_root
):
    from sonata_engine import TaskInputs

    config = ScenarioConfig.model_validate(
        {
            "workflow": "loadtest",
            "backend": "k8s",
            "loadProfile": "mixed",
            "completionLatency": True,
            "functions": ["word-stats-java", "word-stats-javascript"],
        }
    )
    executor = RecordingExecutor()
    workflow = build_loadtest_plan(
        config,
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://20.224.195.10:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        repo_root=nanofaas_root,
    )
    load = next(
        unit.task
        for unit in workflow.compile().tasks
        if unit.task.title == "Run the load test"
    )
    assert isinstance(load, Steps)
    preflight = load._steps[0]
    assert isinstance(preflight, Steps)
    assert preflight.title == "Check completion telemetry before load"
    scrape = preflight._steps[-1]
    with pytest.raises(RuntimeError, match="expected sample not scraped"):
        scrape.run(TaskInputs.empty())
    command = " ".join(executor.seen[-1].argv)
    assert "http://20.224.195.10:30081/actuator/prometheus" in command
    assert "Run k6" not in [spec.summary for spec in executor.seen]


def test_two_runs_never_share_a_remote_output_directory(tmp_path):
    """Reproduced: every remote run wrote into one ~/nanofaas-loadtest."""
    environment = EnvironmentConfig.model_validate(
        {"provider": "external", "roles": {"stack": {"host": "stack.example"}}}
    )
    summaries = {
        _resolve_script_and_summary(
            SCENARIO,
            environment,
            remote=True,
            dedicated=False,
            remote_run_dir=None,
            run_dir=tmp_path / run,
        )[1].parent
        for run in ("loadtest-a", "loadtest-b")
    }

    assert len(summaries) == 2


def test_a_remote_run_starts_without_an_earlier_summary(tmp_path):
    """A k6 that dies before writing must not leave the last run's summary."""
    stale = tmp_path / "remote/nanofaas-loadtest/recipe-1/k6-summary.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}")

    result = SubprocessShell().run(list(prepare_run_directory_argv(stale, remote=True)))

    assert result.return_code == 0, result.stderr
    assert stale.parent.is_dir()
    assert not stale.exists()


@pytest.mark.nanofaas
def test_a_remote_load_test_installs_the_chart_that_provisioning_synced(
    tmp_path, nanofaas_root, monkeypatch
):
    platform = tmp_path / "platform"
    platform.mkdir()
    monkeypatch.setenv("NANOFAAS_PLATFORM_ROOT", str(platform))
    executor = RecordingExecutor()
    workflow = build_loadtest_plan(
        SCENARIO.model_copy(update={"backend": "k8s", "recipe_profile": None}),
        EnvironmentConfig.model_validate(
            {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
        ),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://127.0.0.1:30080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        repo_root=nanofaas_root,
        fetcher=FakeFetcher(),
    )

    install = next(c for c in _run(workflow, executor) if "helm upgrade" in c)
    assert " /home/ubuntu/nanolab-helm/nanofaas " in install
