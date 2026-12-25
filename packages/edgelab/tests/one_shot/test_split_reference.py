"""One-shot plans and verdicts recorded before the split into its own package.

The recorded file is the reference: when a comparison fails, the code changed.
`python -m tests.one_shot.test_split_reference` prints the current state.
"""

import copy
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import yaml
from pydantic import ValidationError

from edgelab.config.inputs import load_environment, load_scenario, presets_root
from edgelab.one_shot import infrastructure
from edgelab.plans import experiment as one_shot_experiment
from edgelab.plans import qualification as one_shot_qualification
from edgelab.plans.calibration import build_one_shot_calibration_plan
from edgelab.plans.observation import build_one_shot_observation_plan
from edgelab.tasks.trace import experiment_trace
from tests.catalog_fixture import make_function
from tests.one_shot.test_multisite_configuration import LOGGING
from tests.one_shot.test_multisite_configuration import environment as multisite

RECORDED = json.loads(
    (Path(__file__).parent / "fixtures/split-reference.json").read_text()
)
STAGES = ("calibration", "qualification", "experiment", "observation")
FUNCTION = "one-shot-workload-rust"
LOCAL = {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
ARTIFACT = {"path": "artifact.json", "sha256": "a" * 64}


def normalized_plan(workflow, *hidden: Path) -> list[dict]:
    """List every compiled unit in order, with its steps and what it needs."""

    def clean(text: str) -> str:
        for path in hidden:
            text = text.replace(str(path), "<tmp>")
        return re.sub(r"[0-9a-f]{12,}", "<id>", text)

    return [
        {
            "title": f"{entry.kind}: {clean(entry.task.title)}",
            "steps": [clean(step.title) for step in getattr(entry.task, "_steps", ())],
            "after": sorted(clean(need.title) for need in entry.required_resources),
        }
        for entry in workflow.compile().tasks
    ]


def verdict(load, path: Path) -> dict:
    """Say whether a document is accepted, and otherwise every reason."""
    try:
        load(path)
    except ValidationError as error:
        # The class name in the message changes when a model moves.
        reasons = [
            ".".join(map(str, row["loc"])) + ": " + row["msg"] for row in error.errors()
        ]
    except ValueError as error:
        reasons = [str(error)]
    else:
        return {"accepted": True, "error": None}
    text = "\n".join(reasons).replace(str(path.parent), "<tmp>")
    return {"accepted": False, "error": text}


def preset(stage: str) -> Any:
    root = presets_root() / "scenarios"
    return load_scenario(root / f"one-shot-{stage}.yaml").model_copy(deep=True)


def plan(stage: str, directory: Path, monkeypatch, supervision=None) -> list[dict]:
    """Build one public plan over the whole real topology, acquiring nothing."""
    make_function(directory, "one-shot-workload", "rust")
    monkeypatch.setenv("NANOFAAS_ROOT", str(directory))
    monkeypatch.setenv("NANOLAB_WORKSPACE", str(directory / "workspace"))
    monkeypatch.setattr(infrastructure, "host_capacity", lambda: (128, 131072))
    monkeypatch.setattr(infrastructure, "external_vm_cpus", lambda: 0)
    for module in (one_shot_qualification, one_shot_experiment):
        monkeypatch.setattr(module, "read_profile", lambda _: object())
    rates = {node: {FUNCTION: 24} for node in ("edge-0", "edge-1")}
    monkeypatch.setattr(
        one_shot_experiment,
        "read_qualification",
        lambda _: SimpleNamespace(
            period_seconds=20, matrix=[{"cell": {"id": "wide", "rates": rates}}]
        ),
    )
    environment_file = directory / "environment.yaml"
    environment_file.write_text(yaml.safe_dump(LOCAL))
    environment = load_environment(environment_file)
    where: dict[str, Any] = {"run_dir": directory / "run", "repo_root": directory}
    if stage != "observation":
        build = {
            "calibration": build_one_shot_calibration_plan,
            "qualification": one_shot_qualification.build_one_shot_qualification_plan,
            "experiment": one_shot_experiment.build_one_shot_experiment_plan,
        }[stage]
        workflow = build(preset(stage), environment, supervision=supervision, **where)
        return normalized_plan(workflow, directory)
    scenario = preset("experiment")
    settings = scenario.one_shot
    settings.timing = preset("qualification").one_shot.timing
    if settings.operational_limits is None:
        from edgelab.config.settings import OperationalLimits

        settings.operational_limits = OperationalLimits()
    freeze = directory / "freeze"
    freeze.mkdir()
    trace = experiment_trace(
        settings, period=20, aliases={FUNCTION: "one-shot-workload"}
    )
    for name, document in {
        "freeze.json": {"files": {}, "source": str(directory)},
        "operator-protocol.json": {
            "oracleMaxAgeSeconds": 600,
            "maxOperationalFraction": 0.1,
        },
        "trace.json": trace.model_dump(mode="json"),
    }.items():
        (freeze / name).write_text(json.dumps(document))
    workflow = build_one_shot_observation_plan(
        scenario,
        environment,
        freeze_dir=freeze,
        run_dir=directory / "run",
        supervision=cast(
            Any, SimpleNamespace(resource=lambda value, _name, _check: value)
        ),
    )
    return normalized_plan(workflow, directory)


def documents() -> dict[str, tuple[str, dict]]:
    """Name every judged document: shipped files, then one broken rule each."""
    root = presets_root()
    shipped = {
        path.name: ("scenario", yaml.safe_load(path.read_text()))
        for path in sorted((root / "scenarios").glob("one-shot-*.yaml"))
    }
    for name in (
        "multipass-one-shot.yaml.example",
        "multisite-one-shot.yaml.example",
        "multipass-opentofu.yaml.example",
    ):
        path = root / "environments" / name
        shipped[name] = ("environment", yaml.safe_load(path.read_text()))
    base = {
        "workflow": "one-shot-calibration",
        "backend": "container",
        "functions": [FUNCTION],
        "oneShot": {
            "provider": "multipass",
            "purpose": "workflow-validation",
            "nodes": [
                {"id": "edge-0", "kind": "edge"},
                {"id": "edge-1", "kind": "edge"},
                {"id": "cloud", "kind": "cloud"},
            ],
            "functions": {FUNCTION: {"input": {"seed": 7}}},
        },
    }
    nested = base["oneShot"]
    scenarios = {
        "minimal": {},
        "no settings": {"oneShot": None},
        "k8s backend": {"backend": "k8s"},
        "control-plane image": {"controlPlaneImage": "unused.invalid/cp:1"},
        "function images": {"functionImages": {FUNCTION: "unused.invalid/f:1"}},
        "null image defaults": {"controlPlaneImage": None, "functionImages": {}},
        "unconsumed options": {"concurrencyControl": True, "autoscaling": True},
        "unknown option": {"unexpected": 1},
        "other functions": {"functions": ["word-stats-java"]},
        "no functions": {"functions": []},
        "native server": {"controlPlaneRuntime": "native"},
        "missing recipe": {"recipeProfile": "missing.yaml"},
        "azure provider": {"oneShot": nested | {"provider": "azure"}},
        "unknown setting": {"oneShot": nested | {"unexpected": 1}},
        "duplicate nodes": {
            "oneShot": nested
            | {"nodes": [*[{"id": "edge-0", "kind": "edge"}] * 2, nested["nodes"][2]]}
        },
        "qualification without profile": {"workflow": "one-shot-qualification"},
        "experiment without profile": {"workflow": "one-shot-experiment"},
        "experiment without qualification": {
            "workflow": "one-shot-experiment",
            "oneShot": nested | {"profile": ARTIFACT},
        },
        "experiment": {
            "workflow": "one-shot-experiment",
            "oneShot": nested | {"profile": ARTIFACT, "qualification": ARTIFACT},
        },
    }
    site = multisite()["sites"]["spark-35"]
    environments = {
        "local machines": LOCAL,
        "placed": multisite(logging=LOGGING),
        "unknown site": multisite(placement={"edge-1": "elsewhere"}),
        "azure without its block": multisite(azure=None),
        "site named azure": multisite(sites={"azure": site}),
        "sites on azure provider": multisite(provider="azure"),
        "site by name": multisite(sites={"spark-35": site | {"address": "a.example"}}),
        "placement without sites": multisite(sites={}),
        "logging without placement": LOCAL | {"logging": LOGGING},
        "logging without cpus": multisite(logging={"cpus": []}),
        "removed loki binary": multisite(logging=LOGGING | {"lokiBinary": "/l"}),
        "opentofu on local": {"provider": "local", "provisioning": "opentofu"},
        "opentofu": LOCAL | {"provisioning": "opentofu"},
        "unknown provisioning": LOCAL | {"provisioning": "other"},
        "no stack name": {"provider": "multipass"},
    }
    return (
        shipped
        | {name: ("scenario", base | patch) for name, patch in scenarios.items()}
        | {name: ("environment", data) for name, data in environments.items()}
    )


def judge(name: str, directory: Path) -> dict:
    kind, document = documents()[name]
    path = directory / "document.yaml"
    # A copy, because YAML would otherwise write shared parts as aliases.
    path.write_text(yaml.safe_dump(json.loads(json.dumps(copy.deepcopy(document)))))
    return verdict(load_scenario if kind == "scenario" else load_environment, path)


def capture(directory: Path) -> dict:
    plans = {}
    for stage in STAGES:
        (directory / stage).mkdir()
        with pytest.MonkeyPatch.context() as patch:
            plans[stage] = plan(stage, directory / stage, patch)
    return {
        "plans": plans,
        "documents": {name: judge(name, directory) for name in documents()},
    }


@pytest.mark.parametrize("stage", STAGES)
def test_a_plan_keeps_its_steps_and_their_order(stage, tmp_path, monkeypatch):
    built = plan(stage, tmp_path, monkeypatch)
    assert len(built) > 20
    assert built == RECORDED["plans"][stage]


# What supervision adds to a plan: one resource per platform, nothing else.
ATTACH = "Attach the workbench supervisor"


@pytest.mark.parametrize("stage", ["calibration", "qualification", "experiment"])
def test_supervising_a_plan_only_attaches_the_supervisor(stage, tmp_path, monkeypatch):
    built = plan(stage, tmp_path, monkeypatch, supervision=cast(Any, object()))
    attached = [row["title"] for row in built if ATTACH in row["title"]]
    # Each repetition's supervisor is detached before the next one is attached.
    assert attached
    assert attached == [f"acquire: {ATTACH}", f"release: Release {ATTACH}"] * (
        len(attached) // 2
    )
    others = [
        row | {"after": [need for need in row["after"] if need != ATTACH]}
        for row in built
        if ATTACH not in row["title"]
    ]
    assert others == RECORDED["plans"][stage]


def test_every_judged_document_is_recorded():
    assert set(documents()) == set(RECORDED["documents"])


# EdgeLab does not know the options of NanoLab's other workflows, so it refuses
# them as it refuses any unknown option, one line each.
CHANGED = {
    "unconsumed options": "autoscaling: Extra inputs are not permitted\n"
    "concurrencyControl: Extra inputs are not permitted"
}


@pytest.mark.parametrize("name", RECORDED["documents"])
def test_a_document_keeps_its_verdict(name, tmp_path):
    expected = RECORDED["documents"][name]
    if name in CHANGED:
        expected = expected | {"error": CHANGED[name]}
    assert judge(name, tmp_path) == expected


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as scratch:
        print(json.dumps(capture(Path(scratch)), indent=1, ensure_ascii=False))
