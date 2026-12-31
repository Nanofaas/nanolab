"""The soak builds, starts and observes a Rust control plane like the Java one."""

import base64
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from nanolab.config.soak import ImageBuildSpec, SoakConfig, locally_observable
from nanolab.tasks.soak.images import plan_images
from nanolab.workspace.paths import discover_tool_root
from tests.soak.test_runtime import (
    create_local_deployment,
    prepared,
    process_arguments_fixture,
)

MODULES = ["container-deployment-provider", "async-queue"]


def spec(**changes):
    values = {"variant": "rust", "platform": "linux/arm64", "modules": MODULES}
    return ImageBuildSpec(**(values | changes))


def plan(tmp_path, role="control-plane", runtime="native", **changes):
    return plan_images(
        tmp_path,
        {role: spec(**changes)},
        {role: runtime},
        registry="registry.test:5000/nanofaas",
        run_id="run-1",
    )


def rust_config():
    path = discover_tool_root() / "scenarios/memory-soak-smoke-container.yaml"
    raw = yaml.safe_load(path.read_text())["soak"]
    raw["roles"]["control-plane"]["runtime"] = "native"
    raw["images"]["control-plane"]["variant"] = "rust"
    return SoakConfig.model_validate(raw)


def test_plan_compiles_the_selected_modules_from_the_source_snapshot(tmp_path):
    (recipe,) = plan(tmp_path)
    assert recipe.prerequisite_argv is None
    assert recipe.image == "registry.test:5000/nanofaas/control-plane:soak-run-1-arm64"
    assert recipe.bake is not None
    # Bake is run without naming a target, so it builds the default group.
    assert recipe.bake["group"] == {"default": {"targets": ["control-plane"]}}
    (target,) = recipe.bake["target"].values()
    assert target["context"] == "."
    assert target["platforms"] == ["linux/arm64"]
    assert target["args"] == {"MODULES": ",".join(MODULES)}
    assert plan(tmp_path, modules=["async-queue"])[0].recipe_fingerprint != (
        recipe.recipe_fingerprint
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"runtime": "jvm"},
        {"role": "word-stats-java", "modules": []},
        {"modules": []},
        {"build_options": {"BUILDER_IMAGE": "other"}},
    ],
)
def test_plan_rejects_what_the_rust_build_cannot_honour(tmp_path, changes):
    with pytest.raises(ValueError, match=r"runtime|control plane|modules|options"):
        plan(tmp_path, **changes)


def test_only_the_rust_control_plane_may_be_an_observed_native_process():
    config = rust_config()
    assert locally_observable(config)
    config.images["control-plane"].variant = "native-o3"
    assert not locally_observable(config)
    config = rust_config()
    config.roles["word-stats-java"].runtime = "native"
    assert not locally_observable(config)


def test_compiler_hook_reports_the_compiler_of_the_server_crate_only(tmp_path):
    from nanolab.tasks.soak.build_observation import BuildObservationCapture

    (recipe,) = plan(tmp_path)
    work = tmp_path / "workspace"
    work.mkdir()
    capture = BuildObservationCapture(
        recipe,
        tmp_path / "metadata.json",
        work,
        source_fingerprint="source",
        artifact_limit_bytes=1024 * 1024,
    )
    effective = capture.prepare()
    assert effective.bake is not None
    (target,) = effective.bake["target"].values()
    # Fetching the crates compiles nothing, so it has no compiler to report.
    (compile_step,) = (
        line
        for line in target["dockerfile-inline"].splitlines()
        if "RUSTC_WRAPPER=" in line
    )
    assert "xtask -- build" in compile_step
    (hook,) = work.glob(".nanolab-observation-*/observe-builder.py")
    compiler = tmp_path / "rustc"
    compiler.write_text(
        '#!/bin/sh\ntest "$1" = --version && echo "rustc 1.100.1 (abc 2026)"'
        f' || echo "$@" >> {tmp_path}/calls\n'
    )
    compiler.chmod(0o755)
    hook.chmod(0o755)
    frames = tmp_path / "frames"
    for crate in ("serde", "nanofaas_control_plane"):
        subprocess.run(
            [hook, compiler, "--crate-name", crate, "src/lib.rs"],
            check=True,
            env={"PATH": os.environ["PATH"], "NANOLAB_FRAMES": str(frames)},
        )
    assert len((tmp_path / "calls").read_text().splitlines()) == 2
    (line,) = frames.read_text().splitlines()
    assert line.startswith(capture.marker)
    record = json.loads(base64.b64decode(line.removeprefix(capture.marker)))
    assert record["toolchain"] == "rustc"
    assert record["argv"] == [str(compiler), "--version"]
    assert record["output"] == "rustc 1.100.1 (abc 2026)\n"
    assert record["stage"] == "builder"
    assert "nanofaas_control_plane" in record["compiler_command"]


def test_process_reports_its_runtime_arguments_and_retention(tmp_path, monkeypatch):
    module, target, directory = process_arguments_fixture(tmp_path, monkeypatch)
    (directory / "exe").unlink()
    (directory / "exe").symlink_to("/bin/nanofaas")
    (directory / "cmdline").write_bytes(b"/bin/nanofaas\0--listen=0.0.0.0:8080\0")
    (directory / "environ").write_bytes(
        b"NANOFAAS_EXECUTIONSTORE_SYNCTTL=30s\0NANOFAAS_EXECUTIONSTORE_TTL=300s\0"
        b"NANOFAAS_EXECUTIONSTORE_MAXLIFETIME=1800s\0"
    )
    actual = module.observe_local_process(target)
    assert actual["runtime"] == "native"
    assert actual["runtime_options"] == ["--listen=0.0.0.0:8080"]
    assert actual["retention_s"] == {
        "unkeyed-sync-outcome": 30,
        "terminal-key-and-readable-outcome": 300,
        "live-key-and-execution": 1800,
    }
    # A retention nobody gave to the process is not reported as observed.
    (directory / "environ").write_bytes(b"")
    assert "retention_s" not in module.observe_local_process(target)


def test_compose_gives_the_process_its_retention_and_profile(tmp_path):
    value = prepared(tmp_path)
    value.config.roles["control-plane"].runtime = "native"
    value.config.images["control-plane"].variant = "rust"
    deployment = create_local_deployment(value, tmp_path)
    document = json.loads((tmp_path / "soak-compose.json").read_text())
    environment = document["services"]["control-plane"]["environment"]
    assert environment["NANOFAAS_METRICS_PROFILE"] == value.config.metrics_profile
    assert environment["NANOFAAS_EXECUTIONSTORE_SYNCTTL"] == "30s"
    assert environment["NANOFAAS_EXECUTIONSTORE_TTL"] == "300s"
    assert environment["NANOFAAS_EXECUTIONSTORE_MAXLIFETIME"] == "1800s"
    assert "JAVA_TOOL_OPTIONS" not in environment
    # The server refuses to start when asked for an endpoint it does not have.
    assert environment["MANAGEMENT_ENDPOINTS_WEB_EXPOSURE_INCLUDE"] == (
        "health,prometheus"
    )
    assert not any(
        name.startswith("NANOFAAS_EXECUTIONSTORE")
        for name in document["services"]["function-1"]["environment"]
    )
    assert deployment.ownership.always_release
    value.writer.close()


@pytest.mark.parametrize("xtask", ["tools/xtask", "xtask"])
def test_source_is_the_rust_checkout(tmp_path, monkeypatch, xtask):
    from nanolab.tasks.soak.preparation import soak_source_root

    config, java = rust_config(), tmp_path / "java"
    monkeypatch.delenv("NANOFAAS_RUST_ROOT", raising=False)
    with pytest.raises(ValueError, match="NANOFAAS_RUST_ROOT"):
        soak_source_root(config, java)
    monkeypatch.setenv("NANOFAAS_RUST_ROOT", str(tmp_path))
    with pytest.raises(ValueError, match="NANOFAAS_RUST_ROOT"):
        soak_source_root(config, java)
    (tmp_path / "Cargo.lock").write_text("")
    (tmp_path / xtask).mkdir(parents=True)
    assert soak_source_root(config, java) == Path(tmp_path).resolve()
    config.images["control-plane"].variant = "jvm"
    assert soak_source_root(config, java) == java


def test_acceptance_reads_the_modules_of_either_control_plane():
    from nanolab.tasks.soak.acceptance import _compiles_modules

    rust = {"args": {"MODULES": ",".join(MODULES)}}
    assert _compiles_modules(spec(), {}, rust)
    assert not _compiles_modules(spec(), {}, {"args": {"MODULES": "async-queue"}})
    java = spec(variant="jvm")
    assert not _compiles_modules(java, {}, rust)
    argv = ["./gradlew", "-PcontrolPlaneModules=" + ",".join(MODULES)]
    assert _compiles_modules(java, {"prerequisite_argv": argv}, {})
