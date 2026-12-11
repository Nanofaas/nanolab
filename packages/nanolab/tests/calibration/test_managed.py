from nanolab.calibration.config import CalibrationConfig
from nanolab.calibration.managed import function_spec, validate_runtime


def test_managed_warm_and_zero_scaling_have_explicit_resources():
    config = CalibrationConfig(control_plane_image="example")
    warm = function_spec(config, "sha256:abc", "test", 4, 0.5, lifecycle=False)
    assert warm["executionMode"] == "DEPLOYMENT"
    assert "endpointUrl" not in warm
    assert warm["resources"]["limits"] == {"cpu": 0.5, "memoryMiB": 128}
    assert (
        warm["scalingConfig"]["minReplicas"]
        == warm["scalingConfig"]["maxReplicas"]
        == 1
    )
    cold = function_spec(config, "sha256:abc", "test", 1, 1, lifecycle=True)
    assert cold["scalingConfig"]["strategy"] == "INTERNAL"
    assert cold["scalingConfig"]["minReplicas"] == 0


def test_runtime_quota_and_affinity_must_match_registration():
    import pytest

    sample = {
        "cpu.max": "50000 100000",
        "cpuset.cpus.effective": "0-1",
        "memory.max": str(128 * 2**20),
        "memory.swap.max": "0",
    }
    validate_runtime(sample, [0, 1], 0.5, 128)
    with pytest.raises(ValueError, match="CPU quota"):
        validate_runtime(sample, [0, 1], 1, 128)
