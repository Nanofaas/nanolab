"""What EdgeLab reads at run time ships inside its package."""

from importlib.resources import files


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
