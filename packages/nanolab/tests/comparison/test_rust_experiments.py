"""The QR comparisons keep their published Java protocols and change the server."""

import pytest

from nanolab.application.inputs import load_scenario
from nanolab.cli.catalogue import workflow_catalog
from nanolab.cli.comparison import DEFAULT_VARIANTS, campaign_variants
from nanolab.comparison.experiment_02 import (
    EXPERIMENT_02_RUST,
    build_experiment_02_matrix,
)
from nanolab.comparison.matrix import build_experiment_01_matrix
from nanolab.comparison.prepare import rust_build_command
from nanolab.comparison.profiles import (
    contract_for,
    experiment_01_profiles,
    experiment_02_profiles,
)
from nanolab.images.control_plane_variants import (
    EXPERIMENT_01_RUST,
    experiment_01_catalog,
    resolve_variants,
)
from nanolab.tasks.components.helm import (
    control_plane_helm_values,
    helm_set_args,
    rust_comparison_helm_values,
)
from nanolab.tasks.experiment_02.platforms import NanofaasPlatform
from nanolab.workspace.paths import discover_tool_root

ROOT = discover_tool_root()
SCENARIOS = ROOT / "scenarios"


@pytest.mark.parametrize(
    ("name", "reference"),
    [
        ("experiment-01-rust.yaml", "experiment-01.yaml"),
        ("experiment-02-rust.yaml", "experiment-02-pilot.yaml"),
    ],
)
def test_rust_only_changes_matrix(name: str, reference: str) -> None:
    config = load_scenario(SCENARIOS / name)
    java = load_scenario(SCENARIOS / reference)
    assert config.rust_comparison
    assert config.model_copy(update={"rust_comparison": False}) == java
    assert (name, ("azure",)) in workflow_catalog(SCENARIOS)["compare"]
    keys = campaign_variants(config, DEFAULT_VARIANTS)
    assert len(keys) == 4
    with pytest.raises(ValueError, match="Rust"):
        campaign_variants(config, ("nanofaas-p1-jvm",))
    with pytest.raises(ValueError, match="Rust"):
        campaign_variants(java, keys)
    if config.experiment_01:
        assert keys == tuple(EXPERIMENT_01_RUST)
        cells = build_experiment_01_matrix(
            resolve_variants(keys),
            3,
            catalog=tuple(experiment_01_catalog(keys).values()),
        )
        profiles = experiment_01_profiles(ROOT, keys)
        field = "builds"
    else:
        protocol = config.experiment_02
        assert protocol is not None
        assert keys == tuple(EXPERIMENT_02_RUST)
        cells = build_experiment_02_matrix(
            tuple(EXPERIMENT_02_RUST.values()),
            tuple(protocol.budgets),
            3,
            seed=protocol.order_seed,
        )
        profiles = experiment_02_profiles(ROOT, keys)
        field = "configurations"
    assert len({cell.label for cell in cells}) == 12
    contract = contract_for(
        {"experiment": {"profile": config.load_profile, field: dict.fromkeys(keys)}}
    )
    assert tuple(profiles) == keys
    assert contract.shared == keys[0]
    for key, path in profiles.items():
        options = contract.options(key, path)
        assert options["mode"] == "rust"
        assert bool(options["functions"]) == (key == contract.shared)
        assert options["modules"] == sorted(contract.modules(key))
        assert options["cargoEnv"] == (
            {
                "CARGO_PROFILE_RELEASE_LTO": "fat",
                "CARGO_PROFILE_RELEASE_CODEGEN_UNITS": "1",
            }
            if key.endswith("-optimized")
            else {}
        )


def test_rust_subset_never_prepares_java() -> None:
    first, *_, last = EXPERIMENT_01_RUST
    assert list(experiment_01_profiles(ROOT, (last,))) == [first, last]
    first, *_, last = EXPERIMENT_02_RUST
    assert list(experiment_02_profiles(ROOT, (last,))) == [first, last]
    with pytest.raises(ValueError, match="mix"):
        experiment_02_profiles(ROOT, (last, "nanofaas-p1-jvm"))


def test_build_environment_is_local_to_the_publication() -> None:
    command = ("./gradlew", "publishRecipe", "--no-daemon")
    standard = rust_build_command(command, {})
    optimized = rust_build_command(command, {"CARGO_PROFILE_RELEASE_LTO": "fat"})
    assert standard[-3:] == optimized[-3:] == command
    assert "CARGO_PROFILE_RELEASE_LTO=fat" in optimized
    assert "CARGO_PROFILE_RELEASE_LTO=fat" not in standard
    assert "CARGO_PROFILE_RELEASE_LTO" in standard


def test_rust_helm_preserves_limits_and_omits_unavailable_modules() -> None:
    values = control_plane_helm_values(
        namespace="nanofaas",
        control_plane_image="localhost:5000/cp:test",
        expose_node_port=True,
        metrics_profile="advanced",
        container_metrics=True,
    )
    values["controlPlane.resources.limits.cpu"] = "1"
    args = rust_comparison_helm_values(
        helm_set_args(values), ("build-metadata", "k8s-deployment-provider")
    )
    assert "controlPlane.runtime=rust" in args
    assert "controlPlane.image.tag=test" in args
    assert "controlPlane.resources.limits.cpu=1" in args
    assert "controlPlane.modules[1]=k8s-deployment-provider" in args
    assert "prometheus.containerMetrics.enabled=true" in args
    assert "CALLBACK" not in str(args)
    assert "SYNCQUEUE" not in str(args)


def test_docker_p1_uses_rust_provider_with_original_registration() -> None:
    platform = NanofaasPlatform(
        profile="P1",
        control_plane_image="cp",
        function_image="qr",
        modules=("container-deployment-provider", "async-queue", "build-metadata"),
        concurrency=2,
        queue_capacity=200,
        timeout_ms=30000,
        runtime="rust",
    )
    (command,) = platform.commands()
    assert "NANOFAAS_CONTAINERLOCAL_RUNTIMEADAPTER=docker-java" in command
    assert "CALLBACK" not in str(command)
    assert platform.registration()["concurrency"] == 2
    assert platform.registration()["queueSize"] == 200
