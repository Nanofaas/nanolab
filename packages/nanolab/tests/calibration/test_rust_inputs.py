"""Calibration and the multifunction one-shot preset measure the same inputs."""

import json
from importlib.resources import files

import yaml

from nanolab.calibration.rust import RustCalibrationConfig
from nanolab.calibration.workload import WORKLOAD_NAMES
from nanolab.workspace.paths import discover_tool_root


def test_calibration_inputs_equal_the_multifunction_preset():
    preset = yaml.safe_load(
        (
            discover_tool_root() / "scenarios/one-shot-multifunction-calibration.yaml"
        ).read_text()
    )["oneShot"]["functions"]
    inputs = json.loads(
        files("nanolab").joinpath("assets/calibration/rust-inputs.json").read_text()
    )
    assert set(inputs) == WORKLOAD_NAMES
    assert inputs == {name: preset[name + "-rust"]["input"] for name in WORKLOAD_NAMES}
    assert RustCalibrationConfig(workloads=["one-shot-sort"]).payloads() == {
        "one-shot-sort": inputs["one-shot-sort"]
    }
