"""What EdgeLab reads at run time ships inside its package."""

import tomllib
from importlib.resources import files
from pathlib import Path


def test_runtime_assets_and_environment_example_ship_inside_package():
    assets = files("edgelab").joinpath("assets")
    for name in [
        "one-shot/profile-set.schema.json",
        "presets/scenarios/one-shot-heterogeneous-calibration.yaml",
        "presets/scenarios/one-shot-heterogeneous-qualification.yaml",
        "presets/scenarios/one-shot-heterogeneous-pilot.yaml",
        "one-shot/contracts/service-profile.schema.json",
        "presets/environments/multipass-one-shot.yaml.example",
    ]:
        assert assets.joinpath(name).is_file()


def test_an_experiment_names_the_exact_nanolab_it_runs_on():
    """An unrelated `nanolab` exists on PyPI: a range could install it."""
    root = Path(__file__).parents[2]
    project = tomllib.loads((root / "edgelab/pyproject.toml").read_text())["project"]
    nanolab = tomllib.loads((root / "nanolab/pyproject.toml").read_text())["project"]
    assert f"nanolab=={nanolab['version']}" in project["dependencies"]
