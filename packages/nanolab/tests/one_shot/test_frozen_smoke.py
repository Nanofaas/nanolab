"""The multi-site smoke replays the observation's frozen launch up to preflight."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sonata_engine import Steps, Workflow

from nanolab.config import EnvironmentConfig, ScenarioConfig
from nanolab.one_shot.supervision import check_background_worker
from nanolab.plans import one_shot_common as common
from nanolab.plans import one_shot_observation as builder

EWMA = {"provider": "ewma", "windowSeconds": 60, "maxAgeSeconds": 600, "alpha": 0.5}


@pytest.fixture
def observer():
    path = Path(__file__).parents[4] / "scripts/one-shot-observe.py"
    spec = importlib.util.spec_from_file_location("smoke_observer", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("hold", [0, 30])
def test_smoke_is_the_observation_topology_stopped_after_preflight(
    tmp_path, monkeypatch, hold
):
    freeze, raw = tmp_path / "freeze", tmp_path / "raw"
    freeze.mkdir()
    raw.mkdir()
    (freeze / "freeze.json").write_text(
        json.dumps({"files": {}, "source": str(tmp_path)})
    )
    (freeze / "operator-protocol.json").write_text(json.dumps({"forecast": EWMA}))
    platforms, supervised, added = {}, [], []
    topology = SimpleNamespace(
        resources=SimpleNamespace(nodes={}),
        requires=("vms",),
        endpoints={},
        probes={},
        distribution=None,
        function_settings={},
        platform=None,
        neighbor_graph={},
        node_function_settings={},
    )

    def add_platforms(_workflow, _config, _environment, **kwargs):
        platforms.update(kwargs)
        return topology

    def no_load(*_args, **_kwargs):
        raise AssertionError("a smoke generates no load")

    class Recording(Workflow):
        def add(self, task, requires=()):
            added.append((task, requires))
            return self

    monkeypatch.setattr(builder, "add_one_shot_platforms", add_platforms)
    monkeypatch.setattr(common, "clock_health_resource", lambda **_: "clock")
    monkeypatch.setattr(builder, "loadgen_resource", no_load)
    monkeypatch.setattr(builder, "Workflow", Recording)
    supervision = SimpleNamespace(
        resource=lambda value, name, check: (
            supervised.append((value, name, check)) or f"watched-{name}"
        )
    )
    settings = SimpleNamespace(
        timing=object(),
        experiment=SimpleNamespace(warmup_seconds=5),
        operational_limits=object(),
        purpose="workflow-validation",
    )
    builder.build_one_shot_observation_plan(
        ScenarioConfig.model_construct(one_shot=settings),
        EnvironmentConfig(provider="local"),
        freeze_dir=freeze,
        run_dir=raw,
        supervision=supervision,  # pyright: ignore[reportArgumentType]
        smoke_hold_seconds=hold,
    )
    assert platforms["forecast_provider"] == "EWMA"
    assert platforms["forecast_window_seconds"] == 60
    assert platforms["forecast_max_age_seconds"] == 600
    assert supervised == [("clock", "clock", check_background_worker)]
    [(task, requires)] = added
    assert requires == ("vms", "watched-clock")
    assert isinstance(task, Steps)
    steps = task._steps
    assert type(steps[0]).__name__ == "CollectTopologyTask"
    assert [step.title for step in steps[1:]] == (
        ["Hold the topology under supervision"] if hold else []
    )


def test_smoke_refuses_drifted_frozen_inputs_before_any_output(observer, tmp_path):
    freeze, out = tmp_path / "freeze", tmp_path / "out"
    freeze.mkdir()
    (freeze / "trace.json").write_text("{}")
    (freeze / "freeze.json").write_text(
        json.dumps({"files": {"trace.json": "sha256:" + "0" * 64}})
    )
    args = observer.parse_args(["smoke", str(freeze), str(out), "--display", "none"])
    with pytest.raises(SystemExit) as failure:
        observer.main(args)
    assert "frozen bytes changed: trace.json" in str(failure.value.__cause__)
    assert not out.exists()


def test_smoke_runs_the_frozen_plan_to_its_boundary(
    observer, tmp_path, monkeypatch, capsys
):
    freeze, out = tmp_path / "freeze", tmp_path / "out"
    freeze.mkdir()
    preset = (
        Path(__file__).parents[2]
        / "src/nanolab/assets/presets/scenarios/one-shot-calibration.yaml"
    )
    (freeze / "scenario.yaml").write_text(preset.read_text())
    built = {}

    def plan(config, environment, **kwargs):
        built.update(kwargs, provider=environment.provider)
        return SimpleNamespace(run=lambda: None)

    # The launch checks read /proc; the drift test above covers them.
    monkeypatch.setattr(
        observer, "verify_launch", lambda freeze: built.update(f=freeze)
    )
    monkeypatch.setattr(observer, "build_one_shot_observation_plan", plan)
    args = observer.parse_args(
        ["smoke", str(freeze), str(out), "--display", "none", "--hold", "30"]
    )
    observer.main(args)
    assert built["f"] == freeze and built["provider"] == "multipass"
    assert (built["freeze_dir"], built["run_dir"]) == (freeze, out)
    assert built["smoke_hold_seconds"] == 30
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["smoke"] == "passed"
