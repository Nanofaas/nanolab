"""One-shot left NanoLab for EdgeLab: NanoLab names the new home and nothing else."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from nanolab.application.inputs import load_scenario
from nanolab.config import EnvironmentConfig

LOCAL_MULTIPASS = {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}


@pytest.mark.parametrize("stage", ["calibration", "qualification", "experiment"])
def test_nanolab_points_a_one_shot_scenario_to_edgelab(tmp_path, stage):
    scenario = tmp_path / "scenario.yaml"
    scenario.write_text(f"workflow: one-shot-{stage}\nbackend: container\n")
    with pytest.raises(ValueError, match="nanofaas-edgelab: use 'edgelab run"):
        load_scenario(scenario)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("sites", {"lab": {"host": "lab.example"}}),
        ("placement", {"edge": "lab"}),
        ("logging", {"mode": "central"}),
        ("provisioning", "opentofu"),
        ("opentofu", {}),
    ],
)
def test_nanolab_refuses_one_shot_environment_fields(field, value):
    EnvironmentConfig.model_validate(LOCAL_MULTIPASS)
    with pytest.raises(ValidationError, match=f"{field}\n  Extra inputs"):
        EnvironmentConfig.model_validate(LOCAL_MULTIPASS | {field: value})


@pytest.mark.parametrize("name", ["one-shot-calibration.yaml", "one-shot-experiment"])
def test_nanolab_points_a_departed_preset_to_edgelab(tmp_path, monkeypatch, name):
    monkeypatch.setenv("NANOLAB_WORKSPACE", str(tmp_path))
    with pytest.raises(ValueError, match=f"use 'edgelab run {name}'"):
        load_scenario(Path(name))
