import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from sonata_engine import Task, TaskOutcome
from sonata_tasks.execution.bindings import RoleBindings

from nanolab.config.environment import EnvironmentConfig
from nanolab.config.scenario import ScenarioConfig
from nanolab.plans.soak import (
    build_soak_plan,
    compose_frozen_soak_workflow,
)
from nanolab.tasks.compose import DockerComposeProject
from nanolab.tasks.platform import PlatformFunction, PlatformRequest
from nanolab.tasks.resource_tasks import resource_of
from nanolab.tasks.soak.containerd_runtime import (
    BuildExecutionRecorder,
    ContainerdSoakRun,
)
from nanolab.workspace.paths import discover_tool_root


def test_constructor_compiles_deferred_pipeline_without_side_effects(tmp_path):
    workflow = build_soak_plan(
        SimpleNamespace(workflow="soak", soak=object()),  # pyright: ignore[reportArgumentType]
        SimpleNamespace(provider="local"),  # pyright: ignore[reportArgumentType]
        RoleBindings({"host": _CompileOnlyExecutor()}),
        run_dir=tmp_path / "run",
        repo_root=tmp_path,
        tool_root=tmp_path,
    )
    titles = [task.task.title for task in workflow.compile().tasks]
    measure = next(
        i for i, title in enumerate(titles) if "single-version soak" in title
    )
    # Both are acquired before the measurement and released after it:
    # preparation pushes application images into the registry, and the helper
    # build both pushes into it and builds through the builder.
    before, after = titles[:measure], titles[measure + 1 :]
    assert any("Acquire local registry" in title for title in before)
    assert any("buildx builder" in title for title in before)
    assert any("Release local registry" in title for title in after)
    assert any("buildx builder" in title for title in after)
    assert not (tmp_path / "run").exists()


def test_compiled_platform_resources_outlive_measurement(tmp_path, monkeypatch):
    import nanolab.tasks.soak.composition as composition

    cleanup = {}

    def cleanup_commands(run_dir, timeout_s, artifact_limit):
        cleanup.update(
            run_dir=run_dir,
            timeout_s=timeout_s,
            artifact_limit=artifact_limit,
        )
        return object()

    monkeypatch.setattr(composition, "LocalCleanupCommands", cleanup_commands)
    digest = "registry/image@sha256:" + "a" * 64
    request = PlatformRequest(
        backend="container",
        functions=(PlatformFunction("fn", digest, "{}", ()),),
        build_images=False,
        build_control_plane=False,
        control_plane_image=digest,
    )

    class Measure(Task):
        title = "Measure and report"
        observer = object()

        def stop_observer(self):
            pass

        def run(self, inputs):
            return TaskOutcome(value=None)

    ownership = resource_of(
        "Own endpoint",
        lambda inputs: None,
        lambda inputs, value: None,
    )
    workflow = compose_frozen_soak_workflow(
        request,
        RoleBindings({"host": _CompileOnlyExecutor()}),
        project=DockerComposeProject(
            "unique-soak",
            tmp_path / "compose.yml",
            "http://127.0.0.1:18080",
            build=False,
        ),
        measurement=Measure(),
        ownership=ownership,
        cwd=tmp_path,
        api_endpoint="http://127.0.0.1:18080",
        role_endpoints=("http://127.0.0.1:18081/metrics",),
        release_timeout_s=75.0,
    )
    tasks = workflow.compile().tasks
    consumer = next(
        index
        for index, task in enumerate(tasks)
        if task.task.title == "Measure and report"
    )
    assert all(
        index > consumer for index, task in enumerate(tasks) if task.kind == "release"
    )
    assert len(tasks[consumer].required_resources) >= 4
    titles = [task.task.title for task in tasks]
    ready = next(i for i, title in enumerate(titles) if "every role" in title)
    assert ready < consumer
    assert not any("Build image" in task.task.title for task in tasks)
    assert cleanup["timeout_s"] == 75.0


def test_measurement_waits_until_every_role_answers(monkeypatch):
    """A Rust server is ready long before a JVM function beside it."""
    import nanolab.tasks.soak.composition as module

    answers = {"http://cp": ["up"], "http://fn": [ConnectionResetError(), "up"]}
    asked = []

    def collect(url, timeout):
        asked.append(url)
        answer = answers[url].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(module, "collect_http", collect)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    module.wait_for_roles(tuple(answers), timeout_s=5)
    assert asked == ["http://cp", "http://fn", "http://fn"]

    answers["http://fn"] = [ConnectionRefusedError("refused")]
    with pytest.raises(RuntimeError, match="http://fn"):
        module.wait_for_roles(("http://fn",), timeout_s=0)


class _CompileOnlyExecutor:
    def binding_key(self, role):
        return f"compile-only:{role}"

    def run(self, task, *, dry_run=False):
        raise AssertionError("plan construction must not execute commands")


def test_function_registration_uses_api_not_management_readiness(tmp_path, monkeypatch):
    import nanolab.tasks.soak.composition as module

    digest = "registry/image@sha256:" + "b" * 64
    request = PlatformRequest(
        backend="container",
        functions=(PlatformFunction("fn", digest, "{}", ()),),
        build_images=False,
        build_control_plane=False,
        control_plane_image=digest,
    )
    ownership = resource_of(
        "Own endpoint",
        lambda inputs: None,
        lambda inputs, value: None,
    )
    observed = {}

    def add_platform(workflow, request, **kwargs):
        observed.update(kwargs)
        return SimpleNamespace(resources=(), functions=(ownership,))

    monkeypatch.setattr(module, "add_platform", add_platform)
    monkeypatch.setattr(module, "isolated_compose_resource", lambda *a, **k: ownership)
    compose_frozen_soak_workflow(
        request,
        RoleBindings({"host": _CompileOnlyExecutor()}),
        project=DockerComposeProject(
            "owned",
            tmp_path / "compose.yaml",
            "http://127.0.0.1:18081/actuator/health/readiness",
            build=False,
        ),
        measurement=SimpleNamespace(observer=object()),  # pyright: ignore[reportArgumentType]
        ownership=ownership,
        role_endpoints=(),
        cwd=tmp_path,
        api_endpoint="http://127.0.0.1:18080",
    )
    assert observed["local_endpoint"] == "http://127.0.0.1:18080"


def test_the_plan_acquires_a_builder_that_can_reach_the_local_registry(
    tmp_path, monkeypatch
):
    """Nothing else pins the driver option, and without it the run cannot publish.

    A `docker-container` builder runs buildkitd in a container of its own, so its
    `localhost` is itself: the build succeeds and the push into the registry this
    run just acquired does not. That failure lands after the build, so the option
    is pinned here rather than discovered there.
    """
    import nanolab.plans.soak as plan

    seen: list[dict] = []
    real = plan.buildx_builder_resource
    monkeypatch.setattr(
        plan,
        "buildx_builder_resource",
        lambda **kwargs: (seen.append(kwargs), real(**kwargs))[1],
    )

    build_soak_plan(
        SimpleNamespace(workflow="soak", soak=object()),  # pyright: ignore[reportArgumentType]
        SimpleNamespace(provider="local"),  # pyright: ignore[reportArgumentType]
        RoleBindings({"host": _CompileOnlyExecutor()}),
        run_dir=tmp_path / "run",
        repo_root=tmp_path,
        tool_root=tmp_path,
    )

    assert len(seen) == 1
    assert seen[0]["driver_options"] == (
        "network=host",
        "image=moby/buildkit@sha256:"
        "1e110c71d389d6d24f67b9438e2f7b8da749a6ff407b22a1631e025c95599368",
    )
    assert seen[0]["name"] != "nanolab-heap-analysis"
    assert seen[0]["exclusive"] is True
    assert seen[0]["use"] is False


@pytest.mark.nanofaas
def test_containerd_soak_plan_uses_stack_runtime_without_compose(
    tmp_path, monkeypatch, control_plane_dir
):
    from nanolab.plans import containerd_soak

    original = containerd_soak.control_plane_resource
    artifacts = []

    def capture(run, **kwargs):
        artifacts.append(kwargs["artifact"])
        return original(run, **kwargs)

    monkeypatch.setattr(containerd_soak, "control_plane_resource", capture)
    scenario = discover_tool_root() / "scenarios/memory-soak-smoke-containerd.yaml"
    config = ScenarioConfig.model_validate(yaml.safe_load(scenario.read_text()))
    environment = EnvironmentConfig.model_validate(
        {
            "provider": "multipass",
            "roles": {"stack": {"name": "owned-soak-vm"}},
            "containerdMavenRepository": "/tmp/test-containerd-maven",
        }
    )
    workflow = build_soak_plan(
        config,
        environment,
        RoleBindings({"host": _CompileOnlyExecutor(), "stack": _CompileOnlyExecutor()}),
        run_dir=tmp_path / "run",
        repo_root=Path(os.environ["NANOFAAS_ROOT"]),
        tool_root=discover_tool_root(),
    )
    titles = [task.task.title for task in workflow.compile().tasks]
    assert artifacts == [
        Path(environment.target("stack").remote_home)
        / "nanofaas"
        / control_plane_dir
        / "build/libs/app.jar"
    ]
    assert any("rootless containerd test registry" in title for title in titles)
    assert any("rootless containerd test runtime" in title for title in titles)
    assert any("soak measurement" in title for title in titles)
    assert not any("Compose" in title or "Docker project" in title for title in titles)
    assert not (tmp_path / "run").exists()
    tasks = [item.task for item in workflow.compile().tasks]
    build = next(task for task in tasks if task.title == "Build control plane")
    measure = next(task for task in tasks if isinstance(task, ContainerdSoakRun))
    from sonata_tasks.command import CommandTask

    assert isinstance(build, CommandTask)
    assert isinstance(build.executor, BuildExecutionRecorder)
    assert build.executor is measure.executor
    assert not callable(build.argv)
    assert "-PcontainerdMavenLocal=true" in build.argv


@pytest.mark.nanofaas
def test_containerd_soak_rejects_native_until_binary_build_is_bound(tmp_path):
    scenario = discover_tool_root() / "scenarios/memory-soak-smoke-containerd.yaml"
    data = yaml.safe_load(scenario.read_text())
    data["soak"]["roles"]["control-plane"]["runtime"] = "native"
    data["soak"]["images"]["control-plane"]["variant"] = "native"
    config = ScenarioConfig.model_validate(data)
    environment = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "owned-soak-vm"}}}
    )
    with pytest.raises(ValueError, match="JVM process artifact"):
        build_soak_plan(
            config,
            environment,
            RoleBindings(
                {"host": _CompileOnlyExecutor(), "stack": _CompileOnlyExecutor()}
            ),
            run_dir=tmp_path / "run",
            repo_root=Path(os.environ["NANOFAAS_ROOT"]),
            tool_root=discover_tool_root(),
        )


@pytest.mark.nanofaas
@pytest.mark.parametrize(
    ("role", "field", "value"),
    [
        ("word-stats-java", "variant", "native"),
        ("word-stats-javascript", "build_options", {"RUNTIME_IMAGE": "other"}),
        ("word-stats-java", "mode", "prebuilt"),
    ],
)
def test_containerd_soak_rejects_unapplied_image_recipe_before_acquisition(
    tmp_path, role, field, value
):
    scenario = discover_tool_root() / "scenarios/memory-soak-smoke-containerd.yaml"
    data = yaml.safe_load(scenario.read_text())
    data["soak"]["images"][role][field] = value
    if field == "mode":
        data["soak"]["images"][role]["digest"] = "registry/fn@sha256:" + "a" * 64
        data["soak"]["images"][role]["provenance_receipt"] = "receipt.json"
    config = ScenarioConfig.model_validate(data)
    environment = EnvironmentConfig.model_validate(
        {"provider": "local", "containerdMavenRepository": str(tmp_path / "maven")}
    )
    with pytest.raises(ValueError, match=r"unsupported.*recipe"):
        build_soak_plan(
            config,
            environment,
            RoleBindings(
                {"host": _CompileOnlyExecutor(), "stack": _CompileOnlyExecutor()}
            ),
            run_dir=tmp_path / "run",
            repo_root=Path(os.environ["NANOFAAS_ROOT"]),
            tool_root=discover_tool_root(),
        )
    assert not (tmp_path / "run").exists()


@pytest.mark.nanofaas
def test_containerd_soak_refuses_unimplemented_p24_diagnostics(tmp_path):
    scenario = discover_tool_root() / "scenarios/memory-soak-smoke-containerd.yaml"
    config = ScenarioConfig.model_validate(yaml.safe_load(scenario.read_text()))
    assert config.soak is not None
    config.soak.prerequisites.required_coverage.append("sync")
    environment = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "owned-soak-vm"}}}
    )
    with pytest.raises(ValueError, match="prerequisite and diagnostic adapters"):
        build_soak_plan(
            config,
            environment,
            RoleBindings(
                {"host": _CompileOnlyExecutor(), "stack": _CompileOnlyExecutor()}
            ),
            run_dir=tmp_path / "run",
            repo_root=Path(os.environ["NANOFAAS_ROOT"]),
            tool_root=discover_tool_root(),
        )


SCENARIOS = discover_tool_root() / "scenarios"


def _load_soak_scenario(name: str) -> ScenarioConfig:
    """Load a scenario file the way the CLI does, policy file and all."""
    from nanolab.application.inputs import load_soak_policy

    path = SCENARIOS / name
    resolved, receipt = load_soak_policy(yaml.safe_load(path.read_text()), path)
    assert receipt is not None
    return ScenarioConfig.model_validate(resolved)


def test_the_switch_soak_declares_both_modules_and_the_step():
    """The scenario issue #208 runs: one version, two strategies, one hour."""
    soak = _load_soak_scenario("memory-soak-scheduler-switch-container.yaml").soak
    assert soak is not None

    assert soak.purpose == "p24"
    # `soak` and not `advanced`: every retained-population meter this run's
    # contract observes is registered only under the soak profile, and an absent
    # series is indistinguishable from a probe that never fired.
    assert soak.metrics_profile == "soak"
    # The campaign's criterion is a soak of at least sixty minutes.
    assert soak.phases.steady_s >= 60 * 60
    assert soak.scheduler_switch is not None
    assert soak.scheduler_switch.strategies == ["per-function", "shared-queue"]
    # Two strategies are indexed only when both queue modules are built in, and
    # the admin route is what the PATCH travels over.
    modules = soak.images["control-plane"].modules
    assert {"async-queue", "sync-queue", "runtime-config"} <= set(modules)
    assert (
        "scheduler_switch_duration_seconds_max"
        in soak.roles["control-plane"].required_metrics
    )


def test_the_switch_soak_declares_the_populations_the_soak_profile_publishes():
    """A population nothing declares is one no criterion can be held to.

    The control plane registers them (`CapacityMetricsConfiguration`) and the
    run's profile publishes them, but the sampler takes a metric's unit from the
    declaration and a `Criterion` may only name a metric its role declared
    required. Left out, they are readable in `samples.jsonl` with unit "unknown"
    and unusable by the contract this run is judged against.

    Both sides are held to the names nanolab already knows — the load-test
    catalogue declines each of them for exactly one reason, this run's collector
    — so the table and the scenario cannot agree merely by being emptied
    together: a subset check an empty table satisfies is not a pin.
    """
    from nanolab.tasks.soak.runtime import POPULATION_UNITS
    from tests.metrics.test_catalogue_coverage import _NOT_COLLECTED

    known = {
        name
        for name, reason in _NOT_COLLECTED.items()
        if reason == "sampled by the soak population collector"
    }
    scenario = yaml.safe_load(
        (SCENARIOS / "memory-soak-scheduler-switch-container.yaml").read_text()
    )
    required = scenario["soak"]["roles"]["control-plane"]["required_metrics"]

    assert len(known) == 5  # the catalogue's own declination, not this test's
    assert set(POPULATION_UNITS) == known
    assert known <= set(required)


def test_the_switch_policy_keeps_the_shared_memory_contract():
    """The duplicated p24 criteria must not drift from the approved ones.

    A scenario cannot attach one more criterion to a shared policy file: the
    loader replaces the whole criteria list. So the switch soak restates the
    contract, and this is what stops the two copies disagreeing about a budget.
    """
    shared = yaml.safe_load((SCENARIOS / "memory-soak-policy.yaml").read_text())
    switch = yaml.safe_load(
        (SCENARIOS / "scheduler-switch-soak-policy.yaml").read_text()
    )
    by_id = {criterion["id"]: criterion for criterion in switch["criteria"]}

    for criterion in shared["criteria"]:
        assert by_id[criterion["id"]] == criterion
    assert set(by_id) - {c["id"] for c in shared["criteria"]} == {
        "control-plane.scheduler-switch-pause",
        "control-plane.scheduler-switch-pause-p99",
    }


def test_the_switch_pause_criterion_carries_the_frozen_millisecond_budget():
    """250 ms in the meter's unit, with the frozen number not raised."""
    switch = yaml.safe_load(
        (SCENARIOS / "scheduler-switch-soak-policy.yaml").read_text()
    )
    by_id = {criterion["id"]: criterion for criterion in switch["criteria"]}
    pause = by_id["control-plane.scheduler-switch-pause"]

    assert pause["metric"] == "scheduler_switch_duration_seconds_max"
    assert pause["unit"] == "seconds"
    assert pause["operation"] == "maximum"
    assert pause["threshold"] * 1000 == 250


def test_the_switch_p99_criterion_carries_the_frozen_budget_and_its_quantile():
    """100 ms on the bucket family, with the frozen number not raised.

    The two budgets are the same timer read two ways, so this pins both that the
    p99 is derived from the family rather than from a single series, and that its
    threshold is the frozen 100 ms in the unit Micrometer serves.
    """
    switch = yaml.safe_load(
        (SCENARIOS / "scheduler-switch-soak-policy.yaml").read_text()
    )
    by_id = {criterion["id"]: criterion for criterion in switch["criteria"]}
    p99 = by_id["control-plane.scheduler-switch-pause-p99"]

    assert p99["metric"] == "scheduler_switch_duration_seconds_bucket"
    assert p99["unit"] == "seconds"
    assert p99["operation"] == "percentile"
    assert p99["quantile"] == 0.99
    assert p99["threshold"] * 1000 == 100
    # Declared required for its role, without which no criterion may name it.
    scenario = yaml.safe_load(
        (SCENARIOS / "memory-soak-scheduler-switch-container.yaml").read_text()
    )
    roles = scenario["soak"]["roles"]
    for criterion in switch["criteria"]:
        assert criterion["metric"] in roles[criterion["role"]]["required_metrics"]


def test_the_switch_soaks_gc_evidence_names_sources_the_worker_emits():
    """A completion source the worker never writes can never be observed.

    The declared name is compared three times over: against the helper's
    `full_gc_source`, against the `source` the worker stamps into its
    `full_gc_completed` event, and against that same event in the post-GC
    acceptance gate. Anything outside `GC_SOURCES` fails all three, on every run,
    for a collection that did happen -- so the declaration is pinned to the
    vocabulary the worker actually speaks rather than to a plausible-looking
    name.
    """
    from nanolab.tasks.soak.diagnostic_helper import GC_SOURCES

    soak = yaml.safe_load(
        (SCENARIOS / "memory-soak-scheduler-switch-container.yaml").read_text()
    )["soak"]
    declared = soak["diagnostics"]["gc_completion_evidence"]
    assert set(declared) == {
        role
        for role, operations in soak["diagnostics"]["operations"].items()
        if "gc" in operations
    }
    assert set(declared.values()) <= set(GC_SOURCES.values())
    for role, source in declared.items():
        runtime = soak["roles"][role]["runtime"]
        if runtime in GC_SOURCES:
            assert source == GC_SOURCES[runtime]


def recipe_scenario():
    from nanolab.application.inputs import load_scenario

    path = discover_tool_root() / "scenarios/memory-soak-smoke-recipe-container.yaml"
    return load_scenario(path)


def test_recipe_selection_reaches_deferred_preparation(tmp_path):
    from nanolab.tasks.soak.runtime import RunSingleVersionSoak

    config = recipe_scenario()
    workflow = build_soak_plan(
        config,
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": _CompileOnlyExecutor()}),
        run_dir=tmp_path / "run",
        repo_root=tmp_path,
        tool_root=tmp_path,
    )
    task = next(
        item.task
        for item in workflow.compile().tasks
        if isinstance(item.task, RunSingleVersionSoak)
    )
    assert task.options.preparation.recipe_profile == config.recipe_profile
    assert task.options.preparation.registry == "127.0.0.1:5000/nanofaas"
    assert task.options.preparation.recipe_builder == task.options.helper_builder
    assert task.options.helper_builder.startswith("nanolab-soak-recipe-")
    assert not (tmp_path / "run").exists()


def test_recipe_profile_rejected_before_resources(tmp_path):
    config = recipe_scenario()
    assert config.soak is not None
    for image in config.soak.images.values():
        image.platform = "linux/amd64"
    with pytest.raises(ValueError, match=r"recipe|Recipe"):
        build_soak_plan(
            config,
            EnvironmentConfig(provider="local"),
            RoleBindings({"host": _CompileOnlyExecutor()}),
            run_dir=tmp_path / "run",
            repo_root=tmp_path,
            tool_root=tmp_path,
        )
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("bootstrap_failure", [False, True])
@pytest.mark.parametrize("purpose", ["smoke", "p24"])
def test_recipe_owned_resources_cleanup_preserves_selection(
    tmp_path, monkeypatch, bootstrap_failure, purpose
):
    import sonata_tasks.registry as registry_module
    from sonata_tasks.execution.models import TaskResult

    seen = []

    class Executor:
        def binding_key(self, role):
            return "host-test"

        def run(self, task, **kwargs):
            seen.append(task.argv)
            stdout = "test"
            create = next(
                (args for args in seen if args[:3] == ("docker", "buildx", "create")),
                None,
            )
            if task.argv[:3] == ("docker", "buildx", "ls"):
                stdout = create[create.index("--name") + 1] if create else ""
            if create and task.argv[:3] == ("docker", "buildx", "inspect"):
                name = create[create.index("--name") + 1]
                node = create[create.index("--node") + 1]
                stdout = (
                    f"Name: {name}\nDriver: docker-container\nNodes:\nName: {node}\n"
                )
            missing = task.argv[:2] == ("docker", "inspect")
            failure = bootstrap_failure and "--bootstrap" in task.argv
            return TaskResult(
                task.task_id,
                "failed" if failure else "passed",
                1 if missing or failure else 0,
                stdout=stdout,
                stderr="bootstrap failed" if failure else "",
            )

    class FailRuntime(Task):
        title = "Synthetic runtime failure"

        def __init__(self, *args, **kwargs):
            self.builder = kwargs["recipe_builder"]
            self.options = kwargs["options"]

        def run(self, inputs):
            assert (
                inputs.resource(self.builder) == self.options.preparation.recipe_builder
            )
            raise RuntimeError("runtime failed after acquiring resources")

    original_registry = registry_module.docker_registry_resource
    monkeypatch.setattr(
        "nanolab.tasks.compose.docker_registry_resource",
        lambda **kwargs: original_registry(**kwargs, ready=lambda: True),
    )
    monkeypatch.setattr("nanolab.plans.soak.RunSingleVersionSoak", FailRuntime)
    monkeypatch.setattr(
        "nanolab.tasks.soak.preparation.check_local_process_support",
        lambda config: None,
    )
    workflow = build_soak_plan(
        recipe_scenario() if purpose == "smoke" else p24_recipe_scenario(),
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": Executor()}),
        run_dir=tmp_path / "run",
        repo_root=tmp_path,
        tool_root=tmp_path,
    )
    with pytest.raises(RuntimeError, match=r"runtime failed|bootstrap failed"):
        workflow.run()
    create = next(argv for argv in seen if argv[:3] == ("docker", "buildx", "create"))
    assert "--use" not in create
    assert "network=host" in create
    assert any(arg.startswith("image=moby/buildkit@sha256:") for arg in create)
    name = create[create.index("--name") + 1]
    assert any(argv[:3] == ("docker", "buildx", "rm") and name in argv for argv in seen)
    removed_registry = [argv for argv in seen if argv[:2] == ("docker", "rm")]
    assert len(removed_registry) == 1 and "-v" in removed_registry[0]
    assert not any(argv[:3] == ("docker", "buildx", "use") for argv in seen)


def test_recipe_environment_accepts_container_smoke_soak():
    from nanolab.plans.validate import require_recipe_environment

    require_recipe_environment(recipe_scenario(), EnvironmentConfig(provider="local"))


def p24_recipe_scenario():
    """Load the shipped P24 scenario with the recipe it no longer selects."""
    from nanolab.application.inputs import load_scenario

    root = discover_tool_root()
    config = load_scenario(root / "scenarios/memory-soak-sync-container.yaml")
    return config.model_copy(
        update={"recipe_profile": root / "recipes/soak-container-p24-jvm.yaml"}
    )


def test_p24_recipe_plan_is_deferred(tmp_path):
    from nanolab.plans.validate import require_recipe_environment
    from nanolab.tasks.soak.runtime import RunSingleVersionSoak

    config = p24_recipe_scenario()
    require_recipe_environment(config, EnvironmentConfig(provider="local"))
    workflow = build_soak_plan(
        config,
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": _CompileOnlyExecutor()}),
        run_dir=tmp_path / "run",
        repo_root=tmp_path,
        tool_root=tmp_path,
    )
    tasks = workflow.compile().tasks
    runtime = next(
        item.task for item in tasks if isinstance(item.task, RunSingleVersionSoak)
    )
    assert runtime.options.preparation.recipe_profile == config.recipe_profile
    assert runtime.options.preparation.recipe_builder == runtime.options.helper_builder
    assert runtime.options.preparation.registry == "127.0.0.1:5000/nanofaas"
    assert config.recipe_profile is not None
    assert not (tmp_path / "run").exists()
