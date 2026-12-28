"""Cover what the concurrency-governor loadtest scenario must set up to prove anything.

Every check here is about isolating the governor. If the autoscaler is compiled
in, or the replica count is free to move, then `function_effective_concurrency`
— which is replicas x per-replica target — changes for reasons the run cannot
attribute, and a green result means nothing.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

import pytest
import yaml
from sonata_tasks.execution.bindings import RoleBindings
from sonata_tasks.registry import docker_registry_resource

from nanolab.application.loadtest_policy import (
    BURST_TOTAL_BUDGET,
    CONCURRENCY_CEILING,
    CONCURRENCY_QUEUE_SIZE,
    OPEN_LOOP_PEAK_RPS,
    burst_peak_vus,
    concurrency_control_setup,
    controller_settings,
    is_co_tenancy,
    k6_environment,
    load_script_name,
)
from nanolab.config.environment import EnvironmentConfig
from nanolab.config.scenario import ScenarioConfig
from nanolab.plans.loadtest import (
    _additional_modules,
    _default_stages,
    build_loadtest_plan,
    compose_control_plane_modules,
    compose_settings,
    concurrency_budget,
    shared_cpuset,
    waits_for_parking,
)
from nanolab.tasks.platform import Backend
from tests.catalog_fixture import make_function

from .test_loadtest import NoopPrometheus, RecordingExecutor

PLAIN_SCENARIO = ScenarioConfig.model_validate(
    {"workflow": "loadtest", "backend": "container", "functions": ["word-stats-java"]}
)

AUTOSCALING_SCENARIO = ScenarioConfig.model_validate(
    {
        "workflow": "loadtest",
        "backend": "container",
        "autoscaling": True,
        "functions": ["word-stats-java"],
    }
)

CONCURRENCY_SCENARIO = ScenarioConfig.model_validate(
    {
        "workflow": "loadtest",
        "backend": "container",
        "concurrencyControl": True,
        "functions": ["word-stats-java"],
    }
)


def test_scenario_rejects_running_the_governor_alongside_the_autoscaler() -> None:
    with pytest.raises(ValueError, match="cannot run together with autoscaling"):
        ScenarioConfig.model_validate(
            {
                "workflow": "loadtest",
                "backend": "container",
                "concurrencyControl": True,
                "autoscaling": True,
                "functions": ["word-stats-java"],
            }
        )


def test_scenario_rejects_the_governor_outside_the_loadtest_workflow() -> None:
    with pytest.raises(ValueError, match="only supported by the loadtest workflow"):
        ScenarioConfig.model_validate(
            {
                "workflow": "validate",
                "backend": "container",
                "concurrencyControl": True,
                "functions": ["word-stats-java"],
            }
        )


def test_the_autoscaler_is_not_compiled_in() -> None:
    modules = _additional_modules(
        autoscaling=False, hpa=False, concurrency_control=True
    )

    assert "autoscaler" not in modules
    assert "concurrency-control" in modules
    # The governor only decides; FunctionQueueState.tryAcquireSlot is what
    # enforces the decision, and it lives in the queue module.
    assert "async-queue" in modules
    # sync-queue's admission control would start rejecting under the heavy
    # phase, which is load the function then never sees.
    assert "sync-queue" not in modules


def test_autoscaling_uses_only_the_queue_that_supplies_scaling_metrics() -> None:
    assert _additional_modules(autoscaling=True, hpa=False) == (
        "autoscaler",
        "async-queue",
    )


def test_replicas_are_pinned_so_the_reading_is_attributable() -> None:
    scaling = concurrency_control_setup(CONCURRENCY_SCENARIO)

    assert scaling is not None
    assert scaling["strategy"] == "NONE"
    assert scaling["minReplicas"] == scaling["maxReplicas"] == 1


def test_the_governor_is_adaptive_and_has_room_under_the_ceiling() -> None:
    scaling = concurrency_control_setup(CONCURRENCY_SCENARIO)

    assert scaling is not None
    control = scaling["concurrencyControl"]
    assert isinstance(control, dict)
    assert control["mode"] == "ADAPTIVE_PER_POD"
    # The effective limit is clamped to the function's `concurrency`, so the
    # ceiling has to sit at or above the highest per-replica target the governor
    # may pick, or the trajectory is flat however the function behaves.
    assert control["maxTargetInFlightPerPod"] <= CONCURRENCY_CEILING
    assert control["minTargetInFlightPerPod"] < control["maxTargetInFlightPerPod"]


def test_setup_is_inert_for_scenarios_that_did_not_ask_for_it() -> None:
    plain = ScenarioConfig.model_validate(
        {
            "workflow": "loadtest",
            "backend": "container",
            "functions": ["word-stats-java"],
        }
    )

    assert concurrency_control_setup(plain) is None


def test_the_load_profile_goes_light_heavy_light() -> None:
    stages = _default_stages(CONCURRENCY_SCENARIO)
    targets = [target for _, target in stages]

    peak = max(targets)
    peak_at = targets.index(peak)
    # Light before and after the peak: the run has to show the limit recovering,
    # not just falling, or a governor stuck at its minimum passes.
    assert targets[0] < peak
    assert targets[-1] < peak
    assert peak_at not in (0, len(targets) - 1)


def test_the_default_profiles_of_the_other_modes_are_untouched() -> None:
    plain = ScenarioConfig.model_validate(
        {
            "workflow": "loadtest",
            "backend": "container",
            "functions": ["word-stats-java"],
        }
    )
    autoscaling = ScenarioConfig.model_validate(
        {
            "workflow": "loadtest",
            "backend": "container",
            "autoscaling": True,
            "functions": ["word-stats-java"],
        }
    )

    assert _default_stages(plain) == (("15s", 1), ("30s", 3))
    assert _default_stages(autoscaling) == (
        ("10s", 10),
        ("20s", 20),
        ("90s", 20),
        ("10s", 0),
    )


def test_the_container_image_is_built_with_only_the_needed_modules() -> None:
    modules = compose_control_plane_modules(
        _additional_modules(autoscaling=False, hpa=False, concurrency_control=True)
    )

    assert set(modules.split(",")) == {
        "container-deployment-provider",
        "concurrency-control",
        "forecasting",
        "async-queue",
    }


def test_scenarios_that_ask_for_nothing_get_a_valid_autoscaling_module_set() -> None:
    assert compose_control_plane_modules(()) == (
        "container-deployment-provider,autoscaler,async-queue"
    )


def test_the_plan_still_compiles_for_the_governor_scenario(
    tmp_path: Path, nanofaas_root: Path
) -> None:
    workflow = build_loadtest_plan(
        CONCURRENCY_SCENARIO,
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
        control_plane_url="http://127.0.0.1:8080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path,
        repo_root=nanofaas_root,
    )

    assert workflow is not None


@pytest.mark.parametrize(
    ("scenario", "backend", "expected"),
    [
        (CONCURRENCY_SCENARIO, "container", False),
        (CONCURRENCY_SCENARIO, "k8s", False),
        (AUTOSCALING_SCENARIO, "container", False),
        (AUTOSCALING_SCENARIO, "k8s", True),
        (PLAIN_SCENARIO, "k8s", False),
    ],
)
def test_only_an_autoscaling_kubernetes_run_waits_for_parking(
    scenario: ScenarioConfig, backend: Backend, expected: bool
) -> None:
    """The park-at-zero wait shells out to kubectl and waits for an autoscaler.

    It was gated on the replica floor alone, which is 0 whenever HPA is off, so
    it ran on runs with no autoscaler and on the container backend, where there
    is no cluster to ask. The first real run of the governor scenario spent 182s
    waiting for a parking that could never happen, then failed on sudo.

    This checks the decision, not the wiring: the preflight is assembled inside a
    composite that a recording executor never reaches, so a plan-level assertion
    passes whether the gate is right or wrong.
    """
    assert waits_for_parking(scenario, backend, replica_floor=0) is expected


def test_the_governor_run_offers_real_concurrency() -> None:
    """Little's law decides whether the experiment is valid at all.

    A closed-loop VU keeps S/(S+Z) of a request in flight, so the script's
    default 50ms think time against a 2.5ms function offers roughly one
    concurrent request however many VUs are added. A measured run confirmed it:
    180s at 25 VUs held a mean of 1.0 in flight against a limit of 8, so the
    function was never concurrent and the governor had nothing to react to.
    """
    env = k6_environment(CONCURRENCY_SCENARIO, "http://cp:8080", "word-stats-java")

    assert env["K6_THINK_SECONDS"] == "0"


def test_other_runs_keep_the_scripts_own_think_time() -> None:
    for scenario in (AUTOSCALING_SCENARIO, PLAIN_SCENARIO):
        assert "K6_THINK_SECONDS" not in k6_environment(
            scenario, "http://cp:8080", "fn"
        )


def test_the_governor_run_uses_the_single_function_load_script() -> None:
    """Hammer one function with the given stages through `autoscaling.js`.

    The default script carries a 100ms think time that held offered concurrency
    near 2 against a limit of 8, so the run measured nothing.
    """
    assert load_script_name(CONCURRENCY_SCENARIO) == "autoscaling.js"
    assert load_script_name(AUTOSCALING_SCENARIO) == "autoscaling.js"
    assert load_script_name(PLAIN_SCENARIO) == "two-vm-function-invoke.js"


CO_TENANCY_SCENARIO = ScenarioConfig.model_validate(
    {
        "workflow": "loadtest",
        "backend": "container",
        "concurrencyControl": True,
        "functions": ["word-stats-java", "word-stats-java-lite"],
    }
)


BURST_SCENARIO = ScenarioConfig.model_validate(
    {
        "workflow": "loadtest",
        "backend": "container",
        "concurrencyControl": True,
        "concurrencyMode": "BUDGETED",
        "loadProfile": "burst",
        "functions": ["word-stats-java", "word-stats-java-lite"],
    }
)


ADAPTIVE_BURST_SCENARIO = BURST_SCENARIO.model_copy(
    update={"concurrency_mode": "ADAPTIVE_PER_POD"}
)


def test_the_burst_peak_is_calibrated_against_the_tightest_limit_on_offer() -> None:
    """Calibrate the burst peak against the tightest limit on offer.

    The first run of this profile set the peak from the per-function ceiling of
    8 while BUDGETED constrains the SUM: under contention each function held
    about 4 of 104 places against 105 arrivals, so one mode overflowed by
    arithmetic and the other did not, and the 86,302 rejections that followed
    said nothing about the controller.
    """
    env = k6_environment(BURST_SCENARIO, "http://cp:8080", "fn")

    # 12 shared by two, plus the queue, three short of overflowing.
    assert env["K6_PEAK_VUS"] == "103"
    share = BURST_TOTAL_BUDGET // len(BURST_SCENARIO.functions)
    assert int(env["K6_PEAK_VUS"]) < share + CONCURRENCY_QUEUE_SIZE


def test_both_modes_are_offered_exactly_the_same_load() -> None:
    """A peak that moved with the mode would make the two runs incomparable."""
    assert burst_peak_vus(ADAPTIVE_BURST_SCENARIO) == burst_peak_vus(BURST_SCENARIO)


def test_the_budget_stays_inside_the_window_that_makes_it_mean_anything() -> None:
    """Keep the budget inside the window that makes it mean anything.

    Above `functions x ceiling` nothing is ever scarce; below
    `functions x (peak - queue)` the rejections are manufactured by arithmetic.
    """
    functions = len(BURST_SCENARIO.functions)
    peak = burst_peak_vus(BURST_SCENARIO)

    assert functions * CONCURRENCY_CEILING > BURST_TOTAL_BUDGET
    assert functions * (peak - CONCURRENCY_QUEUE_SIZE) <= BURST_TOTAL_BUDGET


def test_the_burst_profile_drives_the_two_function_script() -> None:
    assert load_script_name(BURST_SCENARIO) == "co-tenancy-burst.js"
    assert load_script_name(CO_TENANCY_SCENARIO) == "co-tenancy.js"


def test_the_budget_is_only_pinned_where_it_can_bind() -> None:
    """Pin the budget only where it can bind.

    Left alone it scales with the control plane's cores — 44 on this host — so
    two functions capped at 8 each could never exhaust it, every ask would be
    granted in full, and BUDGETED would be an expensive way to be per-function.
    """
    assert concurrency_budget(BURST_SCENARIO) == "12"
    # ADAPTIVE never consults it, and a single function has nobody to share with.
    assert concurrency_budget(CO_TENANCY_SCENARIO) == ""
    assert concurrency_budget(CONCURRENCY_SCENARIO) == ""


SOJOURN_SCENARIO = ScenarioConfig.model_validate(
    {
        "workflow": "loadtest",
        "backend": "container",
        "concurrencyControl": True,
        "concurrencyMode": "SOJOURN",
        "loadProfile": "burst",
        "functions": ["word-stats-java", "word-stats-java-lite"],
    }
)


def test_sojourn_is_held_to_the_promise_the_load_generator_checks() -> None:
    """Hold sojourn mode to the promise the load generator checks.

    For this mode `targetLatencyMs` is end-to-end, not service time. Reusing the
    service-time SLO would hold it to a number it can never reach — the wait
    alone was measured at four times it — so it would search continuously and
    never rest.
    """
    settings = controller_settings(SOJOURN_SCENARIO)

    assert settings["mode"] == "SOJOURN"
    assert settings["targetLatencyMs"] == 50
    # No weight and no gradient thresholds: it divides no budget and steps
    # towards no target.
    assert "weight" not in settings
    assert "upscaleCooldownMs" not in settings


def test_sojourn_and_adaptive_are_offered_the_same_load() -> None:
    """Offer sojourn and adaptive the same load.

    Both govern one function at a time, so the pair isolates the control signal.
    A peak that moved with the mode would confound it with the load.
    """
    assert burst_peak_vus(SOJOURN_SCENARIO) == burst_peak_vus(ADAPTIVE_BURST_SCENARIO)
    # And no budget is pinned for it, since it has none to divide.
    assert concurrency_budget(SOJOURN_SCENARIO) == ""


OPEN_LOOP_SCENARIO = ScenarioConfig.model_validate(
    {
        "workflow": "loadtest",
        "backend": "container",
        "concurrencyControl": True,
        "concurrencyMode": "SOJOURN",
        "loadProfile": "openloop",
        "functions": ["word-stats-java", "word-stats-java-lite"],
    }
)


def test_open_arrivals_are_offered_as_a_rate_not_as_held_requests() -> None:
    """Offer open arrivals as a rate, not as held requests.

    Closed-loop VUs pin the number in the system, so queue depth is VUs minus
    limit and no controller can move it by more than a few percent — which is why
    two modes reading different signals landed within 2% of each other. A rate
    lets the queue grow from demand instead.
    """
    env = k6_environment(OPEN_LOOP_SCENARIO, "http://cp:8080", "fn")

    assert env["K6_PEAK_RPS"] == "1800"
    # The closed-loop knob has no meaning here and must not leak in.
    assert "K6_PEAK_VUS" not in env


def test_the_open_loop_profile_drives_its_own_script() -> None:
    assert load_script_name(OPEN_LOOP_SCENARIO) == "open-loop.js"
    assert load_script_name(BURST_SCENARIO) == "co-tenancy-burst.js"


def test_the_open_loop_peak_asks_for_more_than_the_pair_can_serve() -> None:
    """Ask for more than the pair can serve.

    The queue only grows if demand exceeds capacity. Measured saturation on the
    shared cores was around 1,400 served per second per function.
    """
    assert OPEN_LOOP_PEAK_RPS > 1_400


def test_the_control_plane_runtime_defaults_to_the_jvm_build() -> None:
    """Default the control plane to the JVM build.

    Only a scenario that says so runs the native image, because that image is
    compiled out of band and would otherwise have to exist for every run.
    """
    assert BURST_SCENARIO.control_plane_runtime == "jvm"
    native = BURST_SCENARIO.model_copy(update={"control_plane_runtime": "native"})
    assert native.control_plane_runtime == "native"


def test_a_second_function_is_what_makes_a_run_co_tenant() -> None:
    """Treat a run with two functions as co-tenant.

    Read from the function list rather than a flag: declaring a neighbour is
    the intent, and a flag that had to agree with the list would be one more
    thing able to contradict it.
    """
    assert is_co_tenancy(CO_TENANCY_SCENARIO)
    assert not is_co_tenancy(CONCURRENCY_SCENARIO)
    assert not is_co_tenancy(PLAIN_SCENARIO)


def test_co_tenant_functions_are_pinned_to_the_same_cores() -> None:
    """Pin co-tenant functions to the same cores.

    Otherwise each gets its own four-CPU quota and on an eleven-core machine
    they never compete — which is what the first co-tenancy run actually
    measured, and why the cross-talk it found was so weak. Only the co-tenancy
    run pins: a single-function run has nobody to share with, and pinning it
    would cap it instead.
    """
    assert shared_cpuset(CO_TENANCY_SCENARIO) == "0-3"
    assert shared_cpuset(CONCURRENCY_SCENARIO) == ""


def test_co_tenancy_drives_its_own_staggered_script() -> None:
    """Drive co-tenancy from its own staggered script.

    The neighbour has to arrive partway through, which one global stage list
    cannot express, so the phases live in the script as k6 scenarios.
    """
    assert load_script_name(CO_TENANCY_SCENARIO) == "co-tenancy.js"
    assert _default_stages(CO_TENANCY_SCENARIO) == ()


def test_the_load_generator_is_told_which_function_is_the_neighbour() -> None:
    env = k6_environment(CO_TENANCY_SCENARIO, "http://cp:8080", "word-stats-java")

    assert env["NANOFAAS_FUNCTION"] == "word-stats-java"
    assert env["NANOFAAS_NEIGHBOUR"] == "word-stats-java-lite"
    assert env["K6_THINK_SECONDS"] == "0"


SATURATION_SCENARIO = ScenarioConfig.model_validate(
    {
        "workflow": "loadtest",
        "backend": "container",
        "concurrencyControl": True,
        "loadProfile": "saturation",
        "functions": ["word-stats-java"],
    }
)


def test_the_slo_is_checked_as_a_percentile_of_what_the_caller_experiences() -> None:
    """Check the SLO as a percentile of what the caller experiences.

    The controller works from the mean of service time, which is the right input
    for a control loop and the wrong thing to promise anyone: a run held its
    mean inside a 10ms target while the tail reached 24ms. k6 checks the
    quantity a caller would state — a percentile, end to end.
    """
    env = k6_environment(CONCURRENCY_SCENARIO, "http://cp:8080", "fn")

    assert env["K6_MAX_P95_MS"] == "50"


def test_a_saturation_run_is_not_marked_red_for_shedding_load() -> None:
    """Do not mark a saturation run red for shedding load.

    Overload is the profile's purpose. Holding it to the ordinary failure budget
    would fail every such run for succeeding, which only teaches people to
    ignore the colour.
    """
    env = k6_environment(SATURATION_SCENARIO, "http://cp:8080", "fn")

    assert env["K6_MAX_FAILED_RATE"] == "0.99"
    assert "K6_MAX_P95_MS" not in env


def test_the_saturation_profile_offers_more_than_the_queue_can_hold() -> None:
    targets = [target for _, target in _default_stages(SATURATION_SCENARIO)]

    # The queue holds 100; anything past limit + queue has nowhere to go but away.
    assert max(targets) > 100


@pytest.mark.nanofaas
@pytest.mark.parametrize("autoscaling", [False, True])
@pytest.mark.parametrize("hpa", [False, True])
@pytest.mark.parametrize("concurrency_control", [False, True])
def test_the_server_accepts_the_modules_it_is_built_with(
    nanofaas_root: Path, autoscaling: bool, hpa: bool, concurrency_control: bool
) -> None:
    """Gradle refuses a selection that leaves out what a module requires."""
    selected = set(_additional_modules(autoscaling, hpa, concurrency_control))

    for name in selected:
        declared = dict(
            line.split("=", 1)
            for line in (nanofaas_root / f"platform/modules/{name}/module.properties")
            .read_text()
            .splitlines()
            if "=" in line
        )
        strong = {m for m in declared.get("requires.strong", "").split(",") if m}
        one_of = {m for m in declared.get("requires.oneOf", "").split(",") if m}
        assert strong <= selected, f"{name} requires {strong - selected}"
        assert not one_of or one_of & selected, f"{name} requires one of {one_of}"


@pytest.mark.parametrize("scenario", [PLAIN_SCENARIO, BURST_SCENARIO])
@pytest.mark.parametrize("image", [None, "registry/control-plane:test"])
def test_container_runs_start_the_compose_file_of_the_platform(
    scenario: ScenarioConfig,
    image: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """They looked for it in the Java checkout, where it no longer is."""
    source, platform = tmp_path / "java", tmp_path / "platform"
    for function in scenario.functions:
        make_function(source, "word-stats", function.removeprefix("word-stats-"))
    compose = platform / "deploy/compose/compose.yaml"
    compose.parent.mkdir(parents=True)
    compose.touch()
    monkeypatch.setenv("NANOFAAS_PLATFORM_ROOT", str(platform))
    monkeypatch.setattr(
        "nanolab.tasks.compose.docker_registry_resource",
        lambda **kwargs: docker_registry_resource(**kwargs, ready=lambda: True),
    )
    executor = RecordingExecutor()
    workflow = build_loadtest_plan(
        scenario,
        EnvironmentConfig(provider="local"),
        RoleBindings({"host": executor, "stack": executor}),
        control_plane_url="http://127.0.0.1:8080",
        prometheus_client=NoopPrometheus(),
        run_dir=tmp_path / "run",
        repo_root=source,
        prebuilt_control_plane_image=image,
    )

    with contextlib.suppress(Exception):
        workflow.run()

    start = next(spec for spec in executor.seen if "up" in spec.argv)
    used, env = Path(start.argv[start.argv.index("-f") + 1]), start.options.env
    assert used.is_file()
    assert ("--build" in start.argv) == (image is None)
    if image is None:
        assert env["NANOFAAS_JAVA_ROOT"] == str(source)
        assert env["NANOFAAS_PLATFORM_COMPOSE"] == str(compose)
    else:
        assert used == compose
        assert env["NANOFAAS_CONTROL_PLANE_IMAGE"] == image
    # An empty budget would configure the module too.
    budget = concurrency_budget(scenario)
    assert env.get("NANOFAAS_CONCURRENCYCONTROL_TOTALBUDGET", "") == budget
    assert ("NANOFAAS_CONCURRENCYCONTROL_TOTALBUDGET" in env) == bool(budget)
    assert env.get("NANOFAAS_CONTAINERLOCAL_CPUSET", "") == shared_cpuset(scenario)


@pytest.mark.nanofaas
def test_the_platform_reads_the_settings_of_a_container_run() -> None:
    """Compose drops a variable its file does not name, and says nothing."""
    compose = Path(os.environ["NANOFAAS_PLATFORM_ROOT"], "deploy/compose/compose.yaml")
    settings = yaml.safe_load(compose.read_text())["services"]["control-plane"]
    named = settings["environment"].keys()
    sent = compose_settings(BURST_SCENARIO).keys()
    assert sent and sent <= named


@pytest.mark.parametrize("backend", ["k8s", "containerd"])
@pytest.mark.parametrize("image", [None, "registry/control-plane:test"])
def test_a_staged_benchmark_gets_the_queue_it_needs(
    backend: Backend,
    image: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without one, users who arrive together are refused by a function that is idle."""
    requests = []

    class StopError(Exception):
        pass

    def stop(**kwargs: object) -> None:
        requests.append(kwargs["additional_modules"])
        raise StopError

    monkeypatch.setattr("nanolab.plans.loadtest._build_platform_request", stop)
    make_function(tmp_path, "word-stats", "java")
    executor = RecordingExecutor()
    for profile in ("quick", "cycle"):
        with pytest.raises(StopError):
            build_loadtest_plan(
                ScenarioConfig(
                    workflow="loadtest",
                    backend=backend,
                    functions=["word-stats-java"],
                    loadProfile=profile,
                ),
                EnvironmentConfig.model_validate(
                    {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
                ),
                RoleBindings({"host": executor, "stack": executor}),
                control_plane_url="http://stack:30080",
                prometheus_client=NoopPrometheus(),
                run_dir=tmp_path / "run",
                repo_root=tmp_path,
                prebuilt_control_plane_image=image,
            )
    # What an image contains was decided when it was built.
    assert requests == [("async-queue",) if image is None else (), ()]
