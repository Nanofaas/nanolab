import pytest

from nanolab.config.one_shot import ArtifactReference
from nanolab.tasks.one_shot.experiment import read_qualification
from nanolab.tasks.resource_tasks import resource_of


def test_changed_timing_artifact_is_refused_before_load(tmp_path):
    from types import SimpleNamespace

    path = tmp_path / "timing.json"
    path.write_text("{}")
    settings = SimpleNamespace(
        protocol_version=1, qualification=ArtifactReference(path=path, sha256="a" * 64)
    )
    with pytest.raises(ValueError, match="hash mismatch"):
        read_qualification(settings)


@pytest.mark.parametrize("frozen_order", [False, True])
def test_plan_passes_preflight_and_evidence_through_explicit_step_scopes(
    tmp_path, monkeypatch, frozen_order
):
    from types import SimpleNamespace
    from typing import Any, cast

    from sonata_engine import Task, TaskOutcome

    from nanolab.plans.one_shot_experiment import build_one_shot_experiment_plan

    target = "nanolab.plans.one_shot_experiment."
    calls = []
    active = set()
    order = []
    resource = resource_of("fake", lambda _: None, lambda *_: None)
    settings = SimpleNamespace(
        provider="multipass",
        protocol_version=1,
        purpose="workflow-validation",
        strict_memory=False,
        seed=7,
        flow_quantum=1,
        functions={"f": SimpleNamespace(input={})},
        nodes=[
            SimpleNamespace(id="edge-0", kind="edge"),
            SimpleNamespace(id="edge-1", kind="edge"),
            SimpleNamespace(id="cloud", kind="cloud"),
        ],
        experiment=SimpleNamespace(
            windows=[
                SimpleNamespace(
                    id="legacy",
                    epochs=1,
                    rates={"edge-0": {"f": 4}, "edge-1": {"f": 4}},
                )
            ],
            repetitions=1,
            generator_vus=2,
            campaign_protocol=None,
            campaign_block=None,
        ),
    )
    scenario = SimpleNamespace(
        workflow="one-shot-experiment", one_shot=settings, functions=["f"]
    )
    qualification = SimpleNamespace(
        period_seconds=20,
        matrix=[
            {
                "cell": {
                    "id": "balanced",
                    "rates": {"edge-0": {"f": 4}, "edge-1": {"f": 4}},
                }
            }
        ],
    )
    monkeypatch.setattr(target + "read_profile", lambda _: object())
    monkeypatch.setattr(target + "read_qualification", lambda _: qualification)
    monkeypatch.setattr(
        target + "resolve_function_definition", lambda *_: SimpleNamespace(family="f")
    )
    monkeypatch.setattr(
        target + "add_one_shot_platforms",
        lambda *args, **kwargs: SimpleNamespace(
            requires=(resource,),
            endpoints=dict.fromkeys(["edge-0", "edge-1", "cloud"], resource),
            probes={},
            platform=SimpleNamespace(loadgen=lambda **_: resource),
        ),
    )
    common = "nanolab.plans.one_shot_common."
    monkeypatch.setattr(common + "clock_health_resource", lambda **_: resource)
    monkeypatch.setattr(target + "evidence_collector_resource", lambda *_: resource)

    class Preflight(Task):
        title = "preflight"

        def __init__(self, *args, **kwargs):
            pass

        def run(self, inputs):
            return TaskOutcome(value="preflight-evidence")

    class Freeze(Preflight):
        title = "freeze"

        def __init__(self, *_args, **kwargs):
            self.mode = kwargs["mode"]

        def run(self, inputs):
            assert inputs.upstream() == "preflight-evidence"
            assert active == {self.mode + ":" + n.id for n in settings.nodes}
            order.append(self.mode)
            calls.append("frozen")
            return TaskOutcome()

    class Empty(Preflight):
        title = "empty"

        def run(self, inputs):
            return TaskOutcome()

    class Collect(Preflight):
        title = "collect"

        def run(self, inputs):
            return TaskOutcome(value="run-evidence")

    class Evaluate(Preflight):
        title = "evaluate"

        def run(self, inputs):
            assert inputs.upstream() == "run-evidence"
            calls.append("evaluated")
            return TaskOutcome()

    for name, task in [
        ("FreezeManifestTask", Freeze),
        ("UploadForecastTask", Empty),
        ("RunOneShotLoadTask", Empty),
        ("CollectEvidenceTask", Collect),
        ("EvaluateOneShotTask", Evaluate),
    ]:
        monkeypatch.setattr(target + name, task)
    monkeypatch.setattr(common + "CollectTopologyTask", Preflight)
    topology = SimpleNamespace(resources=SimpleNamespace())

    def platforms(*_args, **kwargs):
        mode = kwargs["run_dir"].name.rsplit("-", 1)[-1]
        leases = []
        for node in settings.nodes:
            name = mode + ":" + node.id

            def acquire(_inputs, name=name):
                active.add(name)
                return name

            leases.append(
                resource_of(name, acquire, lambda _inputs, name: active.remove(name))
            )
        return SimpleNamespace(
            requires=(resource, *leases),
            resources=topology.resources,
            endpoints=dict.fromkeys(["edge-0", "edge-1", "cloud"], resource),
            probes={},
            platform=SimpleNamespace(loadgen=lambda **_: resource),
            distribution=resource,
            function_settings={},
            neighbor_graph={},
            node_function_settings={},
        )

    monkeypatch.setattr(target + "add_one_shot_platforms", platforms)
    if frozen_order:
        from nanolab.tasks.one_shot.trace import experiment_trace

        frozen = {
            "trace": experiment_trace(
                cast(Any, settings), period=20, aliases={"f": "f"}
            ),
            "block": {"modes": ["oracle", "ewma", "baseline"]},
        }
        monkeypatch.setattr(target + "read_campaign_binding", lambda _settings: frozen)
    build_one_shot_experiment_plan(
        cast(Any, scenario), cast(Any, object()), run_dir=tmp_path, repo_root=tmp_path
    ).run()
    assert calls == ["frozen", "evaluated"] * 3
    assert not active
    if frozen_order:
        assert order == ["oracle", "ewma", "baseline"]
