"""Parse-time guards for the three independent one-shot workflows."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from edgelab.config.scenario import OneShotScenario


def scenario(workflow: str) -> dict:
    """Build an explicit two-edge and terminal-cloud local topology."""
    return {
        "workflow": workflow,
        "backend": "container",
        "functions": ["one-shot-workload-rust"],
        "oneShot": {
            "schemaVersion": 1,
            "provider": "multipass",
            "purpose": "workflow-validation",
            "nodes": [
                {"id": "edge-0", "kind": "edge"},
                {"id": "edge-1", "kind": "edge"},
                {"id": "cloud", "kind": "cloud"},
            ],
            "functions": {"one-shot-workload-rust": {"input": {"seed": 7}}},
        },
    }


@pytest.mark.parametrize(
    "workflow",
    ["one-shot-calibration", "one-shot-qualification", "one-shot-experiment"],
)
def test_recognizes_three_workflows_with_separate_artifacts(workflow: str) -> None:
    """Qualification consumes service data; experiments consume both artifacts."""
    data = scenario(workflow)
    if workflow != "one-shot-calibration":
        data["oneShot"]["profile"] = {"path": "profile.json", "sha256": "a" * 64}
    if workflow == "one-shot-experiment":
        data["oneShot"]["qualification"] = {"path": "timing.json", "sha256": "b" * 64}
    assert OneShotScenario.model_validate(data).workflow == workflow


@pytest.mark.parametrize("workflow", ["one-shot-qualification", "one-shot-experiment"])
def test_workflow_cannot_recalibrate_implicitly(workflow: str) -> None:
    """Missing prerequisite artifacts fail before resources are acquired."""
    with pytest.raises(ValidationError, match="profile"):
        OneShotScenario.model_validate(scenario(workflow))
    data = scenario(workflow)
    data["oneShot"]["profile"] = {"path": "profile.json", "sha256": "a" * 64}
    if workflow == "one-shot-experiment":
        with pytest.raises(ValidationError, match="qualification"):
            OneShotScenario.model_validate(data)


def test_one_shot_rejects_duplicate_nodes_unknown_options_and_other_providers() -> None:
    """An ambiguous topology or ignored option must never start a run."""
    for patch in ({"provider": "azure"}, {"unexpected": 1}, {"schemaVersion": 2}):
        data = scenario("one-shot-calibration")
        data["oneShot"].update(patch)
        with pytest.raises(ValidationError):
            OneShotScenario.model_validate(data)
    data = scenario("one-shot-calibration")
    data["oneShot"]["nodes"][1]["id"] = "edge-0"
    with pytest.raises(ValidationError, match="unique"):
        OneShotScenario.model_validate(data)


def test_an_unconsumed_option_is_named_as_the_scenario_spells_it():
    data = scenario("one-shot-calibration")
    data["concurrencyControl"] = True
    data["autoscaling"] = True
    with pytest.raises(ValidationError) as refused:
        OneShotScenario.model_validate(data)
    assert [row["loc"] for row in refused.value.errors()] == [
        ("concurrencyControl",),
        ("autoscaling",),
    ]


def test_optimizer_pool_must_fit_at_least_one_replica_per_function():
    data = scenario("one-shot-calibration")
    data["oneShot"]["functions"]["one-shot-workload-rust"]["memoryMiB"] = 1024
    with pytest.raises(ValidationError, match="one replica"):
        OneShotScenario.model_validate(data)


def test_declared_replica_cap_covers_the_entire_optimizer_memory_pool():
    data = scenario("one-shot-calibration")
    data["oneShot"]["nodes"][0]["memoryCapacityMiB"] = 512
    data["oneShot"]["functions"]["one-shot-workload-rust"]["maxReplicas"] = 2
    with pytest.raises(ValidationError, match="replica cap"):
        OneShotScenario.model_validate(data)


def test_strict_memory_is_explicit_and_disabled_for_legacy_scenarios():
    data = scenario("one-shot-calibration")
    legacy = OneShotScenario.model_validate(data)
    assert legacy.one_shot is not None
    assert legacy.one_shot.strict_memory is False
    data["oneShot"]["strictMemory"] = True
    strict = OneShotScenario.model_validate(data)
    assert strict.one_shot is not None
    assert strict.one_shot.strict_memory is True


def valid_scenario(workflow):
    """Build a valid scenario with its workflow prerequisites."""
    data = scenario(workflow)
    if workflow != "one-shot-calibration":
        data["oneShot"]["profile"] = {"path": "profile.json", "sha256": "a" * 64}
    if workflow == "one-shot-experiment":
        data["oneShot"]["qualification"] = {"path": "timing.json", "sha256": "b" * 64}
    return data


@pytest.mark.parametrize(
    "workflow",
    ["one-shot-calibration", "one-shot-qualification", "one-shot-experiment"],
)
@pytest.mark.parametrize(
    "overrides",
    [
        {"controlPlaneImage": "unused.invalid/control-plane:nonexistent"},
        {
            "functionImages": {
                "one-shot-workload-rust": "unused.invalid/function:nonexistent"
            }
        },
        {
            "controlPlaneImage": "unused.invalid/control-plane:nonexistent",
            "functionImages": {
                "one-shot-workload-rust": "unused.invalid/function:nonexistent"
            },
        },
    ],
)
def test_one_shot_rejects_unconsumed_image_overrides(workflow, overrides):
    """One shot rejects unconsumed image overrides."""
    data = valid_scenario(workflow)
    data.update(overrides)
    with pytest.raises(
        ValidationError,
        match="one-shot does not support controlPlaneImage or functionImages "
        "overrides; "
        "select images through recipeProfile and the runtime distribution",
    ):
        OneShotScenario.model_validate(data)


@pytest.mark.parametrize(
    "workflow",
    ["one-shot-calibration", "one-shot-qualification", "one-shot-experiment"],
)
@pytest.mark.parametrize(
    "defaults",
    [
        {},
        {"controlPlaneImage": None},
        {"functionImages": {}},
        {"controlPlaneImage": None, "functionImages": {}},
    ],
)
def test_one_shot_accepts_serialized_image_defaults(workflow, defaults):
    """One shot accepts serialized image defaults."""
    data = valid_scenario(workflow)
    data.update(defaults)
    config = OneShotScenario.model_validate(data)
    assert config.control_plane_image is None and config.function_images == {}
