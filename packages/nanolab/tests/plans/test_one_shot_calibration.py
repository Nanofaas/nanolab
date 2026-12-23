from pathlib import Path

import pytest

from nanolab.config import EnvironmentConfig, ScenarioConfig
from nanolab.plans.one_shot_calibration import build_one_shot_calibration_plan
from tests.catalog_fixture import make_function

pytestmark = pytest.mark.usefixtures("simulated_one_shot_host")


def scenario():
    return ScenarioConfig.model_validate(
        {
            "workflow": "one-shot-calibration",
            "backend": "container",
            "functions": ["one-shot-workload-rust"],
            "oneShot": {
                "provider": "multipass",
                "purpose": "workflow-validation",
                "nodes": [
                    {"id": "edge-0", "kind": "edge"},
                    {"id": "edge-1", "kind": "edge"},
                    {"id": "cloud", "kind": "cloud"},
                ],
                "functions": {
                    "one-shot-workload-rust": {
                        "input": {
                            "iterations": 100,
                            "working_set_bytes": 4096,
                            "seed": 7,
                        }
                    }
                },
            },
        }
    )


def environment():
    return EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )


def test_calibration_compiles_without_provisioning(tmp_path, monkeypatch):
    make_function(tmp_path, "one-shot-workload", "rust")
    monkeypatch.setenv("NANOFAAS_ROOT", str(tmp_path))
    workflow = build_one_shot_calibration_plan(
        scenario(),
        environment(),
        run_dir=tmp_path / "run",
        repo_root=tmp_path,
    )
    compiled = workflow.compile()
    titles = [entry.task.title for entry in compiled.tasks]
    assert any("calibration" in title.lower() for title in titles)
    assert not (tmp_path / "run/profile.json").exists()


def test_wrong_workflow_is_rejected_before_provisioning(tmp_path):
    with pytest.raises(ValueError, match="calibration"):
        build_one_shot_calibration_plan(
            scenario().model_copy(update={"workflow": "validate"}),
            environment(),
            run_dir=tmp_path,
            repo_root=Path.cwd(),
        )


def test_logical_calibration_wires_diagnostic_clock_into_monitor_and_preflight(
    tmp_path, monkeypatch
):
    from nanolab.plans import one_shot_common as module

    config = scenario()
    assert config.one_shot is not None
    config.one_shot.protocol_version = 2
    make_function(tmp_path, "one-shot-workload", "rust")
    monkeypatch.setenv("NANOFAAS_ROOT", str(tmp_path))
    versions = []
    original_clock = module.clock_health_resource
    original_preflight = module.CollectTopologyTask

    def clock(**kwargs):
        versions.append(("monitor", kwargs.get("protocol_version", 1)))
        return original_clock(**kwargs)

    def preflight(*args, **kwargs):
        versions.append(("preflight", kwargs.get("protocol_version", 1)))
        return original_preflight(*args, **kwargs)

    monkeypatch.setattr(module, "clock_health_resource", clock)
    monkeypatch.setattr(module, "CollectTopologyTask", preflight)
    build_one_shot_calibration_plan(
        config,
        environment(),
        run_dir=tmp_path / "run",
        repo_root=tmp_path,
    ).compile()
    assert versions == [("monitor", 2), ("preflight", 2)]


def test_logging_compiles_one_collector_for_every_node(tmp_path, monkeypatch):
    data = scenario().model_dump(by_alias=True, exclude_unset=True)
    data["oneShot"]["functions"]["one-shot-workload-rust"]["cpu"] = 0.5
    data["oneShot"]["observability"] = {
        "logs": {
            "enabled": True,
            "endpoint": "http://10.0.0.1:3100/loki/api/v1/push",
            "backendOwned": True,
            "backendBind": "10.0.0.1",
        }
    }
    config = ScenarioConfig.model_validate(data)
    make_function(tmp_path, "one-shot-workload", "rust")
    monkeypatch.setenv("NANOFAAS_PLATFORM_ROOT", str(tmp_path / "platform"))
    assets = tmp_path / "platform/deploy/observability"
    assets.mkdir(parents=True)
    for filename in ["fluent-bit-journal.conf", "parsers.conf"]:
        (assets / filename).write_text(filename)
    (assets / "loki.yaml").write_text("auth_enabled: false\n")
    monkeypatch.setenv("NANOFAAS_ROOT", str(tmp_path))
    monkeypatch.setenv("NANOLAB_WORKSPACE", str(tmp_path / "workspace"))
    from nanolab.plans import one_shot_calibration

    built = []
    original = one_shot_calibration.add_one_shot_platforms

    def platforms(*args, **kwargs):
        built.append(original(*args, **kwargs))
        return built[-1]

    monkeypatch.setattr(one_shot_calibration, "add_one_shot_platforms", platforms)
    (assets / "parsers.conf").unlink()
    with pytest.raises(ValueError, match=r"parsers\.conf"):
        build_one_shot_calibration_plan(
            config, environment(), run_dir=tmp_path / "missing", repo_root=tmp_path
        )
    (assets / "parsers.conf").touch()
    workflow = build_one_shot_calibration_plan(
        config, environment(), run_dir=tmp_path / "run", repo_root=tmp_path
    )
    compiled = workflow.compile()
    (topology,) = built
    platform = topology.platform
    assert platform is not None and platform.loki is not None
    assert len(platform.collectors) == 3
    assert all(platform.loki in c.requires for c in platform.collectors.values())
    # Resource dependency closure, rather than constructing unused handles.
    acquired = [
        unit.resource
        for unit in compiled.tasks
        if unit.kind == "acquire" and unit.resource is not None
    ]
    assert platform.resource in acquired


def test_multi_function_calibration_qualifies_trace_mixes_before_publication(
    tmp_path, monkeypatch
):
    from tests.one_shot.test_multi_function_trace import inputs

    settings, _records = inputs()
    gate_calls = []
    monkeypatch.setattr(
        "nanolab.plans.one_shot_common.require_resource_overhead",
        lambda settings: gate_calls.append(settings),
    )
    monkeypatch.setattr("nanolab.one_shot.infrastructure.external_vm_cpus", lambda: 0)
    from nanolab.plans import one_shot_calibration

    original = one_shot_calibration.Steps
    titles = []

    def steps(**kwargs):
        titles.extend(task.title for task in kwargs["steps"])
        return original(**kwargs)

    monkeypatch.setattr(one_shot_calibration, "Steps", steps)
    names = list(settings.functions)
    for name in names:
        make_function(tmp_path, name, "rust")
    config = ScenarioConfig.model_validate(
        {
            "workflow": "one-shot-calibration",
            "backend": "container",
            "functions": [name + "-rust" for name in names],
            "oneShot": settings.model_copy(
                update={
                    "functions": {
                        name + "-rust": function
                        for name, function in settings.functions.items()
                    },
                    "nodes": [
                        node.model_copy(
                            update={
                                "function_limits": {
                                    name + "-rust": limit
                                    for name, limit in node.function_limits.items()
                                }
                            }
                        )
                        for node in settings.nodes
                    ],
                }
            ).model_dump(by_alias=True),
        }
    )
    workflow = build_one_shot_calibration_plan(
        config, environment(), run_dir=tmp_path / "run", repo_root=tmp_path
    )
    workflow.compile()
    assert gate_calls == [config.one_shot]
    assert titles.index("Qualify cloud mixtures for synchronized trace") < titles.index(
        "Publish immutable local calibration profile"
    )


def test_calibration_preflight_measures_each_node_against_its_own_inputs(
    tmp_path, monkeypatch
):
    """Reproduced: secondary nodes were checked against the primary images."""
    from nanolab.plans import one_shot_common as module

    config = scenario()
    assert config.one_shot is not None
    make_function(tmp_path, "one-shot-workload", "rust")
    monkeypatch.setenv("NANOFAAS_ROOT", str(tmp_path))
    seen = []
    original = module.CollectTopologyTask

    def preflight(*args, **kwargs):
        seen.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "CollectTopologyTask", preflight)
    build_one_shot_calibration_plan(
        config, environment(), run_dir=tmp_path / "run", repo_root=tmp_path
    ).compile()

    assert len(seen) == 1
    # Configured timeouts and each node's own distribution reach the preflight.
    assert seen[0]["settings"] is config.one_shot
    assert "node_distributions" in seen[0]


def test_calibration_clock_runs_under_the_configured_limits(tmp_path, monkeypatch):
    """Reproduced: the clock monitor ignored the run's operational limits."""
    from nanolab.plans import one_shot_common

    config = scenario()
    make_function(tmp_path, "one-shot-workload", "rust")
    monkeypatch.setenv("NANOFAAS_ROOT", str(tmp_path))
    seen = []
    original = one_shot_common.clock_health_resource

    def clock(**kwargs):
        seen.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(one_shot_common, "clock_health_resource", clock)
    build_one_shot_calibration_plan(
        config, environment(), run_dir=tmp_path / "run", repo_root=tmp_path
    ).compile()

    assert [kwargs["settings"] for kwargs in seen] == [config.one_shot]


def test_every_one_shot_plan_takes_clock_and_preflight_from_one_component():
    """Calibration, qualification, experiment and observation wire one way."""
    import ast
    import pkgutil
    from importlib import import_module

    import nanolab.plans as plans

    calls: dict[str, set[str]] = {}
    for info in pkgutil.iter_modules(plans.__path__):
        module = import_module(f"nanolab.plans.{info.name}")
        if module.__file__ is None:
            continue
        for node in ast.walk(ast.parse(Path(module.__file__).read_text())):
            name = getattr(getattr(node, "func", None), "id", None)
            if isinstance(node, ast.Call) and name in {
                "clock_health_resource",
                "CollectTopologyTask",
                "one_shot_preflight",
            }:
                calls.setdefault(name, set()).add(info.name)

    assert calls == {
        "clock_health_resource": {"one_shot_common"},
        "CollectTopologyTask": {"one_shot_common"},
        "one_shot_preflight": {
            "one_shot_calibration",
            "one_shot_qualification",
            "one_shot_experiment",
            "one_shot_observation",
        },
    }


@pytest.mark.parametrize(
    ("purpose", "overrides", "measured", "strict", "swap", "protocol"),
    [
        ("workflow-validation", {}, {"edge-0", "edge-1"}, False, True, 1),
        ("scientific-experiment", {}, {"edge-0", "edge-1", "cloud"}, False, True, 1),
        (
            "workflow-validation",
            {
                "measured": ["edge-0", "cloud"],
                "reporting": {"cloud"},
                "strict_memory": True,
                "require_no_swap": False,
                "protocol_version": 2,
            },
            {"edge-0", "cloud"},
            True,
            False,
            2,
        ),
    ],
)
def test_one_shot_preflight_scopes_the_clock_and_keeps_caller_choices(
    tmp_path, monkeypatch, purpose, overrides, measured, strict, swap, protocol
):
    from types import SimpleNamespace

    from nanolab.plans import one_shot_common

    seen = []
    monkeypatch.setattr(
        one_shot_common, "clock_health_resource", lambda **kwargs: seen.append(kwargs)
    )
    settings = SimpleNamespace(
        purpose=purpose,
        protocol_version=1,
        strict_memory=False,
        nodes=[
            SimpleNamespace(id="edge-0", kind="edge"),
            SimpleNamespace(id="edge-1", kind="edge"),
            SimpleNamespace(id="cloud", kind="cloud"),
        ],
    )
    topology = SimpleNamespace(
        resources=SimpleNamespace(nodes={}),
        endpoints=dict.fromkeys(["edge-0", "edge-1", "cloud"], "endpoint"),
        probes={},
        distribution=None,
        function_settings={},
        platform=None,
        neighbor_graph={},
        node_function_settings={},
    )
    _, preflight = one_shot_common.one_shot_preflight(
        topology, settings, tmp_path, **overrides
    )

    assert set(seen[0]["endpoints"]) == measured
    assert set(seen[0]["reporting_nodes"]) == overrides.get(
        "reporting", {"edge-0", "edge-1"}
    )
    assert seen[0]["protocol_version"] == preflight.protocol_version == protocol
    assert (preflight.strict_memory, preflight.require_no_swap) == (strict, swap)
