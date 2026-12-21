from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from nanolab.functions.catalog import catalog_root, list_functions
from nanolab.images.plan import NATIVE_JAVA_DOCKERFILE, build_image_plan
from tests.conftest import source_contract_root

pytestmark = pytest.mark.nanofaas

NANOFAAS_ROOT = source_contract_root()
REGISTRY = "registry.test:5000/nanofaas"


def _plan(**kwargs):
    return build_image_plan(NANOFAAS_ROOT, "v0.18.0", registry=REGISTRY, **kwargs)


def _function_image_name(runtime: str, family: str) -> str:
    prefix = {"exec": "bash", "java-lite": "java-lite"}.get(runtime, runtime)
    return f"{prefix}-{family}"


def test_plan_contains_platform_and_every_discovered_function() -> None:
    plan = _plan()
    expected_functions = {
        _function_image_name(function.runtime, function.family)
        for function in list_functions()
        if function.example_dir is not None
    }

    assert {"control-plane", "java-warm-echo", "watchdog"}.issubset(plan.target_names)
    assert expected_functions.issubset(plan.target_names)
    assert "tool-metrics-echo" not in plan.target_names


def _spring_targets() -> set[str]:
    """Platform Spring apps plus every full-Java function in the live catalog."""
    return {"control-plane", "java-warm-echo"} | {
        _function_image_name(function.runtime, function.family)
        for function in list_functions()
        if function.runtime == "java" and function.example_dir is not None
    }


def _java_lite_targets() -> set[str]:
    return {
        _function_image_name(function.runtime, function.family)
        for function in list_functions()
        if function.runtime == "java-lite" and function.example_dir is not None
    }


def test_plan_expands_every_target_across_both_architectures() -> None:
    """The catalog grows, so assert the expansion rule rather than a cell count."""
    plan = _plan()
    cells = [(cell.target.name, cell.architecture, cell.flavor) for cell in plan.cells]

    assert len(cells) == len(set(cells))
    amd64 = {(name, flavor) for name, arch, flavor in cells if arch == "amd64"}
    arm64 = {(name, flavor) for name, arch, flavor in cells if arch == "arm64"}
    assert amd64 == arm64
    assert {target.name for target in plan.targets} == {name for name, _ in amd64}


def test_runtime_flavors_are_expanded_by_build_capability() -> None:
    plan = _plan()
    flavors_by_target = {
        target.name: {cell.flavor for cell in plan.cells if cell.target == target}
        for target in plan.targets
    }

    spring_targets = _spring_targets()
    java_lite_targets = _java_lite_targets()
    assert {name: flavors_by_target[name] for name in spring_targets} == {
        name: {"jvm", "native"} for name in spring_targets
    }
    assert {name: flavors_by_target[name] for name in java_lite_targets} == {
        name: {"native"} for name in java_lite_targets
    }
    assert all(
        flavors == {"default"}
        for name, flavors in flavors_by_target.items()
        if name not in spring_targets | java_lite_targets
    )


def test_candidate_tags_include_architecture_and_non_default_flavor() -> None:
    plan = _plan()

    assert all(
        cell.tag
        == (
            f"v0.18.0-{cell.architecture}"
            if cell.flavor == "default"
            else f"v0.18.0-{cell.architecture}-{cell.flavor}"
        )
        for cell in plan.cells
    )
    assert all(
        cell.image == f"{REGISTRY}/{cell.target.name}:{cell.tag}" for cell in plan.cells
    )


def test_default_candidate_registry_is_stack_local_never_ghcr() -> None:
    plan = build_image_plan(NANOFAAS_ROOT, "v0.18.0", selectors=("watchdog",))

    assert plan.registry == "127.0.0.1:5000/nanofaas"
    assert all(cell.image.startswith("127.0.0.1:5000/nanofaas/") for cell in plan.cells)
    assert all("ghcr.io" not in cell.image for cell in plan.cells)


def test_all_amd64_cells_precede_all_arm64_cells() -> None:
    architectures = [cell.architecture for cell in _plan().cells]

    order = {"amd64": 0, "arm64": 1}
    assert architectures == sorted(architectures, key=lambda a: order[a])


def test_each_discovered_function_dockerfile_maps_to_one_target() -> None:
    plan = _plan()
    for function in list_functions():
        if function.standalone is None:
            continue
        name = _function_image_name(function.runtime, function.family)
        matches = [target for target in plan.targets if target.name == name]
        assert len(matches) == 1
        assert matches[0].dockerfile == function.standalone.context / "Dockerfile"
        assert matches[0].handler == (
            function.family
            if function.example_dir != function.standalone.context
            else None
        )


def test_plan_cells_expand_symmetrically_per_architecture() -> None:
    """Every cell bakes from a Dockerfile now; assert the expansion rule, not a count.

    Each target contributes exactly its declared flavors as cells, and the
    resulting (target, flavor) shape is identical on both architectures.
    """
    plan = _plan()

    shapes_by_architecture = {
        architecture: frozenset(
            (cell.target.name, cell.flavor)
            for cell in plan.cells
            if cell.architecture == architecture
        )
        for architecture in ("amd64", "arm64")
    }
    assert shapes_by_architecture["amd64"]
    assert shapes_by_architecture["amd64"] == shapes_by_architecture["arm64"]
    for target in plan.targets:
        cell_flavors = frozenset(
            cell.flavor for cell in plan.cells if cell.target.name == target.name
        )
        assert cell_flavors == frozenset(target.flavors)


def test_target_selector_filters_before_cell_expansion() -> None:
    plan = _plan(selectors=("watchdog", "java-word-stats"))

    assert plan.target_names == frozenset({"watchdog", "java-word-stats"})
    assert [
        (cell.target.name, cell.architecture, cell.flavor) for cell in plan.cells
    ] == [
        ("java-word-stats", "amd64", "jvm"),
        ("java-word-stats", "amd64", "native"),
        ("watchdog", "amd64", "default"),
        ("java-word-stats", "arm64", "jvm"),
        ("java-word-stats", "arm64", "native"),
        ("watchdog", "arm64", "default"),
    ]


def test_target_selector_rejects_unknown_names() -> None:
    with pytest.raises(ValueError, match="unknown image target: missing"):
        _plan(selectors=("missing",))


def test_spring_jvm_cells_require_boot_jar_before_bake() -> None:
    plan = _plan(selectors=("control-plane", "java-warm-echo", "java-roman-numeral"))
    commands = {
        cell.target.name: cell.prerequisite_command
        for cell in plan.cells
        if cell.architecture == "amd64" and cell.flavor == "jvm"
    }

    assert commands == {
        "control-plane": (
            "./gradlew",
            ":control-plane:bootJar",
            "-PcontrolPlaneModules=all",
            "-PnanofaasBuildType=jvm",
            "-PnanofaasBuildVariant=jvm-g1-c2",
            "-PnanofaasBuildOptimization=c2",
        ),
        **{
            name: (
                str(directory / "gradlew"),
                "-p",
                str(directory),
                "bootJar",
                "--no-daemon",
            )
            for name, directory in {
                "java-warm-echo": catalog_root() / "services/java/warm-echo",
                "java-roman-numeral": catalog_root() / "functions/roman-numeral/java",
            }.items()
        },
    }


def test_plan_metadata_is_immutable() -> None:
    plan = _plan(selectors=("watchdog",))

    with pytest.raises(FrozenInstanceError):
        plan.cells[0].tag = "mutable"  # type: ignore[misc]


def test_plan_discovers_functions_under_the_given_root(tmp_path: Path) -> None:
    """The matrix follows the root it is handed, not NANOFAAS_ROOT.

    Before this, _all_targets read the global catalog while _function_target
    computed example_dir.relative_to(repo_root), so a divergence raised an
    opaque ValueError instead of planning the given tree.
    """
    family = tmp_path / "functions/solo"
    project = family / "python"
    project.mkdir(parents=True)
    (tmp_path / "catalog.yaml").write_text(
        "schemaVersion: 1\nentries: {solo: {path: functions/solo}}\n"
    )
    (family / "function.yaml").write_text("name: solo\n")
    (project / "deploy.yaml").write_text(
        "name: solo\ncatalog: {family: solo, runtime: python}\n"
        "x-cli: {build: {context: '.', dockerfile: Dockerfile}}\n"
    )
    (project / "Dockerfile").write_text("FROM scratch\n")
    plan = build_image_plan(tmp_path, "v0.0.1", registry=REGISTRY)
    assert plan.target_names == {"python-solo"}


def test_java_native_cells_build_from_the_shared_native_dockerfile() -> None:
    plan = _plan(architectures=("amd64",))
    native = [
        cell
        for cell in plan.cells
        if cell.flavor == "native" and cell.target.native_build is not None
    ]
    assert native, "expected Java native cells in the matrix"
    for cell in native:
        if cell.target.catalog_project:
            assert cell.dockerfile.name == "Dockerfile.catalog"
            assert cell.context == cell.target.catalog_project.parent
            continue
        assert cell.dockerfile == (
            Path("tools/native-java/Dockerfile")
            if (NANOFAAS_ROOT / "tools/native-java/Dockerfile").is_file()
            else NATIVE_JAVA_DOCKERFILE
        )
        assert cell.context == Path()
        assert set(cell.build_args) == {
            "NATIVE_TASK",
            "NATIVE_BINARY",
            "GRADLE_ARGS",
            "GRAALVM_DISTRIBUTION",
        }


def test_control_plane_native_cell_carries_the_script_build_args(
    control_plane_dir: Path,
) -> None:
    plan = _plan(architectures=("amd64",))
    cell = next(
        cell
        for cell in plan.cells
        if cell.target.name == "control-plane" and cell.flavor == "native"
    )
    assert cell.build_args == {
        "NATIVE_TASK": ":control-plane:nativeCompile",
        "NATIVE_BINARY": str(
            control_plane_dir / "build/native/nativeCompile/control-plane"
        ),
        "GRADLE_ARGS": (
            "-PcontrolPlaneModules=all -PnativeOptimization=3 -PnativeGc=G1 "
            "-PnanofaasBuildType=native -PnanofaasBuildVariant=native-o3-g1 "
            "-PnanofaasBuildOptimization=3"
        ),
        "GRAALVM_DISTRIBUTION": "oracle",
    }


def test_function_images_do_not_receive_control_plane_build_metadata() -> None:
    """Keep control-plane build metadata out of function images.

    The control plane's identity travels with its own build only: a function
    rebuilt with -PnanofaasBuildType etc. would be a second moving part in every
    comparison the variant matrix is trying to isolate (see
    control_plane_variants).
    """
    plan = _plan(architectures=("amd64",))
    for cell in plan.cells:
        if cell.target.name == "control-plane":
            continue
        if cell.flavor == "jvm":
            assert cell.prerequisite_command is not None
            assert not any("-Pnanofaas" in arg for arg in cell.prerequisite_command)
        elif cell.flavor == "native" and cell.target.native_build is not None:
            assert "-Pnanofaas" not in cell.build_args["GRADLE_ARGS"]


def test_java_release_cells_use_jvm_g1_c2_and_native_o3_g1_profiles() -> None:
    plan = _plan(architectures=("amd64",))

    for cell in plan.cells:
        if cell.flavor == "jvm":
            assert cell.build_args == {"JVM_TUNING": "-XX:+UseG1GC"}
        elif cell.flavor == "native" and cell.target.native_build is not None:
            assert "-PnativeOptimization=3" in cell.build_args["GRADLE_ARGS"]
            assert "-PnativeGc=G1" in cell.build_args["GRADLE_ARGS"]
            assert cell.build_args["GRAALVM_DISTRIBUTION"] == "oracle"


def test_java_function_native_cells_derive_task_and_binary_from_the_family() -> None:
    plan = _plan(architectures=("amd64",))
    checked = 0
    for cell in plan.cells:
        native = cell.target.native_build
        if cell.flavor != "native" or native is None:
            continue
        if (
            not cell.target.name.startswith("java-")
            or cell.target.name == "java-warm-echo"
        ):
            continue
        family = cell.target.name.removeprefix("java-")
        if family.startswith("lite-"):
            family = family.removeprefix("lite-") + "-lite"
        assert native.task == "nativeCompile"
        assert native.binary == Path(f"build/native/nativeCompile/{family}")
        checked += 1
    assert checked, "expected Java function native cells in the matrix"


def test_no_cell_invokes_the_retired_buildpack_task() -> None:
    for cell in _plan(architectures=("amd64",)).cells:
        native = cell.target.native_build
        assert native is None or "bootBuildImage" not in native.task


def test_jvm_and_default_cells_keep_their_own_dockerfile_and_context() -> None:
    for cell in _plan(architectures=("amd64",)).cells:
        if cell.flavor == "native" and cell.target.native_build is not None:
            continue
        assert cell.dockerfile == cell.target.dockerfile
        assert cell.context == cell.target.context
        if cell.target.handler:
            assert cell.build_args == {"FUNCTION_HANDLER": cell.target.handler}
            continue
        assert cell.build_args == (
            {"JVM_TUNING": "-XX:+UseG1GC"} if cell.flavor == "jvm" else {}
        )


@pytest.mark.parametrize(
    ("present", "expected"),
    [
        (["deploy/native-java/Dockerfile"], "deploy/native-java/Dockerfile"),
        (["tools/native-java/Dockerfile"], "tools/native-java/Dockerfile"),
        (
            ["deploy/native-java/Dockerfile", "tools/native-java/Dockerfile"],
            "tools/native-java/Dockerfile",
        ),
    ],
)
def test_native_dockerfile_layout_selection(tmp_path, present, expected):
    from nanolab.images import plan as module

    for relative in present:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    assert module._native_java_dockerfile(tmp_path) == Path(expected)


def test_missing_native_dockerfile_names_both_layouts(tmp_path):
    from nanolab.images import plan as module

    with pytest.raises(FileNotFoundError) as error:
        module._native_java_dockerfile(tmp_path)
    assert "tools/native-java/Dockerfile" in str(error.value)
    assert "deploy/native-java/Dockerfile" in str(error.value)


def test_native_dockerfile_directory_does_not_shadow_legacy_file(tmp_path):
    from nanolab.images import plan as module

    (tmp_path / "tools/native-java/Dockerfile").mkdir(parents=True)
    legacy = tmp_path / "deploy/native-java/Dockerfile"
    legacy.parent.mkdir(parents=True)
    legacy.touch()
    assert module._native_java_dockerfile(tmp_path) == Path(
        "deploy/native-java/Dockerfile"
    )


def test_each_plan_keeps_its_native_path_after_another_root_is_planned(tmp_path):
    from nanolab.images.bake import render_bake

    plans = []
    for layout, native_path, project in [
        ("legacy", "deploy/native-java/Dockerfile", "platform/control-plane"),
        ("current", "tools/native-java/Dockerfile", "platform/control-plane/app"),
    ]:
        root = tmp_path / layout
        for relative in [
            f"{project}/build.gradle",
            f"{project}/Dockerfile",
            "services/java/warm-echo/Dockerfile",
            "runtimes/watchdog/Dockerfile",
            native_path,
        ]:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        plans.append(
            (build_image_plan(root, "v0.0.1", registry=REGISTRY), native_path, project)
        )

    for plan, expected, project in plans:
        rendered = render_bake(plan)["target"]
        for cell in plan.cells:
            if cell.native_build is not None and cell.target.name == "control-plane":
                assert cell.dockerfile == Path(expected)
                assert cell.context == Path()
        assert rendered["control-plane-amd64-native"]["dockerfile"] == expected
        assert rendered["control-plane-amd64-native"]["context"] == "."
        assert rendered["control-plane-amd64-jvm"]["dockerfile"] == "Dockerfile"
        assert rendered["control-plane-amd64-jvm"]["context"] == project
        assert rendered["control-plane-amd64-native"]["args"]["NATIVE_BINARY"] == (
            f"{project}/build/native/nativeCompile/control-plane"
        )
