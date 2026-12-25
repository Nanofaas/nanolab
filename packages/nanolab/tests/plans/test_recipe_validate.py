from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml
from sonata_tasks.execution.bindings import RoleBindings

from nanolab.config.environment import EnvironmentConfig
from nanolab.config.scenario import ScenarioConfig
from nanolab.plans.validate import build_validate_plan, require_recipe_environment
from nanolab.workspace.paths import discover_tool_root
from tests.plans.test_validate import RecordingExecutor


def test_bundled_native_k8s_recipe_plans_without_building(nanofaas_root, tmp_path):
    from nanolab.application.inputs import load_scenario

    config = load_scenario(Path("deployment-lifecycle-k8s-native.yaml"))
    assert config.recipe_profile is not None
    profile = yaml.safe_load(config.recipe_profile.read_bytes())
    assert profile["controlPlane"]["build"]["builder"] == "container"
    executor = RecordingExecutor()
    workflow = build_validate_plan(
        config,
        RoleBindings({"host": executor, "stack": executor}),
        repo_root=nanofaas_root,
        run_dir=tmp_path / "run",
    )
    titles = [entry.task.title for entry in workflow.compile().tasks]
    assert any("metadata" in title for title in titles)
    assert any("recipe" in title for title in titles)
    assert not any("Build control plane" in title for title in titles)
    assert not executor.seen
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("backend", ["container", "containerd", "k8s"])
@pytest.mark.parametrize("constructed", [False, True])
def test_legacy_native_validate_is_rejected_before_planning(
    backend, nanofaas_root, constructed
):
    data = {
        "workflow": "validate",
        "backend": backend,
        "functions": ["word-stats-java"],
        "controlPlaneRuntime": "native",
    }
    if not constructed:
        with pytest.raises(ValueError, match="deployment-lifecycle-k8s-native"):
            ScenarioConfig.model_validate(data)
        return
    config = ScenarioConfig.model_construct(
        workflow="validate",
        backend=backend,
        functions=["word-stats-java"],
        control_plane_runtime="native",
    )
    executor = RecordingExecutor()
    with pytest.raises(ValueError, match="deployment-lifecycle-k8s-native"):
        build_validate_plan(
            config,
            RoleBindings({"host": executor, "stack": executor}),
            repo_root=nanofaas_root,
        )
    assert not executor.seen


@pytest.mark.parametrize("backend", ["container", "containerd", "k8s"])
@pytest.mark.parametrize("explicit", [False, True])
def test_default_recipe_outputs_belong_to_operator_workspace(
    tmp_path, monkeypatch, nanofaas_root, backend, explicit
):
    from nanolab.application.inputs import load_scenario
    from nanolab.plans import validate

    workspace = tmp_path / "operator"
    monkeypatch.setenv("NANOLAB_WORKSPACE", str(workspace))
    output = tmp_path / "explicit" if explicit else None
    selected = []

    class CapturedError(Exception):
        pass

    def capture(**kwargs):
        selected.append(kwargs["run_dir"])
        raise CapturedError

    monkeypatch.setattr(
        validate,
        "recipe_distribution_resource"
        if backend == "container"
        else "recipe_run_resource",
        capture,
    )
    config = load_scenario(Path(f"deployment-lifecycle-{backend}.yaml"))
    environment = EnvironmentConfig.model_validate(
        {
            "provider": "multipass" if backend == "containerd" else "local",
            "roles": {"stack": {"name": "test-stack"}}
            if backend == "containerd"
            else {},
        }
    )
    executor = RecordingExecutor()
    with pytest.raises(CapturedError):
        validate.build_validate_plan(
            config,
            RoleBindings({"host": executor, "stack": executor}),
            repo_root=nanofaas_root,
            tool_root=discover_tool_root(),
            environment=environment,
            run_dir=output,
        )
    assert selected == [(output or workspace / "runs/recipe-preview") / "recipe"]
    assert not workspace.exists()
    assert not executor.seen


def multiarch_profile(tmp_path: Path, **overrides) -> Path:
    base = discover_tool_root() / "recipes/validate-container-jvm.yaml"
    data = yaml.safe_load(base.read_text())
    data["registry"].update(platforms=["linux/amd64", "linux/arm64"], provenance=False)
    data.update(overrides)
    profile = tmp_path / "multiarch.yaml"
    profile.write_text(yaml.safe_dump(data))
    return profile


@pytest.mark.nanofaas
def test_multiarch_plan_reuses_container_lifecycle_without_builds(
    tmp_path: Path,
) -> None:
    profile = multiarch_profile(tmp_path)
    config = ScenarioConfig.model_validate(
        {
            "workflow": "validate",
            "backend": "container",
            "functions": ["word-stats-java"],
            "recipeProfile": str(profile),
        }
    )
    executor = RecordingExecutor()
    run_dir = tmp_path / "run"
    workflow = build_validate_plan(
        config,
        RoleBindings({"host": executor}),
        repo_root=Path(os.environ["NANOFAAS_ROOT"]),
        run_dir=run_dir,
    )
    titles = [step.task.title for step in workflow.compile().tasks]
    assert any("multiarch recipe builder" in title for title in titles)
    assert any("both platforms" in title for title in titles)
    assert any("image" in title.lower() for title in titles)
    assert any("metadata" in title.lower() for title in titles)
    assert any("Invoke" in title for title in titles)
    assert not any("Build image" in title for title in titles)
    assert not executor.seen
    assert not run_dir.exists()


@pytest.mark.nanofaas
def test_multiarch_planning_has_no_host_side_effects(tmp_path: Path) -> None:
    test_multiarch_plan_reuses_container_lifecycle_without_builds(tmp_path)


@pytest.mark.parametrize(
    "failure",
    [
        "k8s",
        "containerd",
        "multipass",
        "services",
        "provenance",
        "platforms",
        "native",
        "loadtest",
    ],
)
def test_unsupported_multiarch_workflow_fails_before_resources(
    tmp_path: Path, failure: str
) -> None:
    profile = multiarch_profile(tmp_path)
    data = yaml.safe_load(profile.read_text())
    if failure == "services":
        data["services"] = [
            {
                "name": "extra",
                "sdk": "java",
                "build": {"mode": "jvm"},
                "container": {"image": "extra"},
            }
        ]
    elif failure == "provenance":
        data["registry"]["provenance"] = True
    elif failure == "platforms":
        data["registry"]["platforms"] = ["linux/arm64"]
    elif failure == "native":
        data["controlPlane"]["build"]["mode"] = "native"
    profile.write_text(yaml.safe_dump(data))
    config = ScenarioConfig.model_validate(
        {
            "workflow": "loadtest" if failure == "loadtest" else "validate",
            "backend": failure if failure in {"k8s", "containerd"} else "container",
            "functions": ["word-stats-java"],
            "recipeProfile": str(profile),
        }
    )
    environment = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "test-stack"}}}
        if failure == "multipass"
        else {"provider": "local"}
    )
    with pytest.raises(ValueError, match=r"multiarch|Multiarch"):
        require_recipe_environment(config, environment)


def test_multiarch_profile_matches_existing_jvm_contract() -> None:
    root = Path(__file__).resolve().parents[2]
    base = yaml.safe_load(
        (discover_tool_root() / "recipes/validate-container-jvm.yaml").read_text()
    )
    profile = yaml.safe_load(
        (
            discover_tool_root() / "recipes/validate-container-multiarch-jvm.yaml"
        ).read_text()
    )
    assert profile["controlPlane"]["modules"] == base["controlPlane"]["modules"]
    assert profile["controlPlane"]["jvm"] == base["controlPlane"]["jvm"]
    assert profile["controlPlane"]["config"] == base["controlPlane"]["config"]
    assert profile["functions"] == base["functions"]
    assert profile["registry"]["platforms"] == ["linux/amd64", "linux/arm64"]
    assert profile["registry"]["provenance"] is False


@pytest.mark.nanofaas
def test_recipe_plan_schedules_publish_without_legacy_builds(tmp_path: Path) -> None:
    profile = discover_tool_root() / "recipes/validate-container-jvm.yaml"
    config = ScenarioConfig.model_validate(
        {
            "workflow": "validate",
            "backend": "container",
            "functions": ["word-stats-java"],
            "recipeProfile": str(profile),
        }
    )
    executor = RecordingExecutor()
    run_dir = tmp_path / "run"
    workflow = build_validate_plan(
        config,
        RoleBindings({"host": executor}),
        repo_root=Path(os.environ["NANOFAAS_ROOT"]),
        tool_root=discover_tool_root(),
        run_dir=run_dir,
    )
    titles = [task.task.title for task in workflow.compile().tasks]
    assert any("Publish recipe" in title for title in titles)
    assert not any("Build image word-stats-java" in title for title in titles)
    assert not run_dir.exists()
    assert not executor.seen


@pytest.mark.nanofaas
def test_one_kubernetes_recipe_scenario_uses_provider_specific_delivery(
    tmp_path: Path,
) -> None:
    profile = discover_tool_root() / "recipes/validate-k8s-jvm.yaml"
    config = ScenarioConfig.model_validate(
        {
            "workflow": "validate",
            "backend": "k8s",
            "functions": ["word-stats-java"],
            "recipeProfile": str(profile),
        }
    )
    executor = RecordingExecutor()
    bindings = RoleBindings({"host": executor, "stack": executor})
    titles_by_provider: dict[str, list[str]] = {}
    for provider in ("local", "multipass"):
        run_dir = tmp_path / provider
        environment = EnvironmentConfig.model_validate(
            {"provider": provider, "roles": {"stack": {"name": "test-stack"}}}
            if provider == "multipass"
            else {"provider": "local"}
        )
        workflow = build_validate_plan(
            config,
            bindings,
            repo_root=Path(os.environ["NANOFAAS_ROOT"]),
            tool_root=discover_tool_root(),
            environment=environment,
            run_dir=run_dir,
        )
        titles_by_provider[provider] = [
            step.task.title for step in workflow.compile().tasks
        ]
        assert not run_dir.exists()
    local = titles_by_provider["local"]
    multipass = titles_by_provider["multipass"]
    assert any("Assemble staged recipe" in title for title in local)
    assert any("Load recipe images" in title for title in local)
    assert any("Forward recipe API" in title for title in local)
    assert not any("Publish staged recipe" in title for title in local)
    assert any("Publish staged recipe" in title for title in multipass)
    assert not any("Load recipe images" in title for title in multipass)
    for titles in (local, multipass):
        assert "Build staged Kubernetes queue probe" not in titles
        assert "Verify Kubernetes recipe image fn-k8s-sync-queue" in titles
    assert not executor.seen


def test_unsupported_recipe_provider_fails_before_provisioning(tmp_path: Path) -> None:
    profile = discover_tool_root() / "recipes/validate-k8s-jvm.yaml"
    config = ScenarioConfig.model_validate(
        {
            "workflow": "validate",
            "backend": "k8s",
            "functions": ["word-stats-java"],
            "recipeProfile": str(profile),
        }
    )
    external = EnvironmentConfig.model_validate(
        {
            "provider": "external",
            "roles": {"stack": {"host": "vm.example", "user": "ubuntu"}},
        }
    )
    with pytest.raises(ValueError, match="provider external"):
        require_recipe_environment(config, external)


@pytest.mark.nanofaas
def test_container_recipe_services_join_existing_validation_cycle(
    tmp_path: Path,
) -> None:

    base = discover_tool_root() / "recipes/validate-container-jvm.yaml"
    profile = tmp_path / "services.yaml"
    data = yaml.safe_load(base.read_text())
    data["services"] = [
        {
            "name": "warm-echo",
            "sdk": "java",
            "build": {"mode": "jvm"},
            "container": {"image": "warm-echo"},
        }
    ]
    profile.write_text(yaml.safe_dump(data))
    config = ScenarioConfig.model_validate(
        {
            "workflow": "validate",
            "backend": "container",
            "functions": ["word-stats-java"],
            "recipeProfile": str(profile),
        }
    )
    executor = RecordingExecutor()
    workflow = build_validate_plan(
        config,
        RoleBindings({"host": executor}),
        repo_root=Path(os.environ["NANOFAAS_ROOT"]),
        tool_root=discover_tool_root(),
        run_dir=tmp_path / "run",
    )
    titles = [step.task.title for step in workflow.compile().tasks]
    assert "Invoke warm-echo" in titles
    assert "Verify recipe image of warm-echo" in titles
    assert "Verify warm-echo HTTP envelope" in titles
    assert any("Release warm-echo" in title for title in titles)
    assert not any("Build image" in title for title in titles)
    assert not executor.seen


@pytest.mark.nanofaas
@pytest.mark.parametrize(
    ("entries", "message"),
    [
        ([{"name": "unsupported", "sdk": "dockerfile"}], "Java invocation"),
        ([{"name": "missing", "sdk": "java"}], "lacks deploy.yaml"),
        ([{"name": "../warm-echo", "sdk": "java"}], "simple component name"),
        ([{"name": "warm-echo", "sdk": "java"}] * 2, "unique registration"),
    ],
)
def test_invalid_recipe_service_fails_before_provisioning(
    tmp_path: Path, entries: list[dict[str, str]], message: str
) -> None:

    from nanolab.application.functions import resolve_recipe_services

    profile = tmp_path / "recipe.yaml"
    profile.write_text(yaml.safe_dump({"services": entries}))
    with pytest.raises(ValueError, match=message):
        resolve_recipe_services(
            profile,
            source_root=Path(os.environ["NANOFAAS_FUNCTIONS_ROOT"]),
            tool_root=discover_tool_root(),
        )


@pytest.mark.nanofaas
def test_watchdog_recipe_uses_artifact_probe_instead_of_registration(
    tmp_path: Path,
) -> None:

    base = discover_tool_root() / "recipes/validate-container-jvm.yaml"
    data = yaml.safe_load(base.read_text())
    data["services"] = [
        {"name": "watchdog", "sdk": "dockerfile", "container": {"image": "watchdog"}}
    ]
    profile = tmp_path / "watchdog.yaml"
    profile.write_text(yaml.safe_dump(data))
    config = ScenarioConfig.model_validate(
        {
            "workflow": "validate",
            "backend": "container",
            "functions": ["word-stats-java"],
            "recipeProfile": str(profile),
        }
    )
    executor = RecordingExecutor()
    workflow = build_validate_plan(
        config,
        RoleBindings({"host": executor}),
        repo_root=Path(os.environ["NANOFAAS_ROOT"]),
        tool_root=discover_tool_root(),
        run_dir=tmp_path / "run",
    )
    titles = [step.task.title for step in workflow.compile().tasks]
    assert "Verify recipe watchdog artifact" in titles
    assert "Invoke word-stats-java" in titles
    assert not any(title in {"Acquire watchdog", "Invoke watchdog"} for title in titles)
    assert not executor.seen


@pytest.mark.parametrize("flavor", ["jvm", "native"])
def test_k8s_recipe_owns_the_queue_probe(flavor):
    profile = discover_tool_root() / f"recipes/validate-k8s-{flavor}.yaml"
    [probe] = yaml.safe_load(profile.read_text())["services"]
    assert (probe["name"], probe["sdk"], probe["build"]["mode"]) == (
        "warm-echo",
        "java",
        "jvm",
    )
    assert probe["container"]["image"] == "java-warm-echo"


def test_k8s_missing_probe_rejected_before_provisioning(tmp_path):
    base = discover_tool_root() / "recipes/validate-k8s-jvm.yaml"
    data = yaml.safe_load(base.read_text())
    data.pop("services", None)
    profile = tmp_path / "custom.yaml"
    profile.write_text(yaml.safe_dump(data))
    config = ScenarioConfig(
        workflow="validate",
        backend="k8s",
        functions=["word-stats-java"],
        recipeProfile=profile,
    )
    with pytest.raises(ValueError, match="warm-echo"):
        require_recipe_environment(config, EnvironmentConfig(provider="local"))


@pytest.mark.parametrize(
    "fault",
    [
        "unknown",
        "native-builder",
        "rust-listener",
        "rust-profile",
        "rust-config",
        "registry",
        "container",
        "build-metadata",
        "containerd-deployment-provider",
    ],
)
def test_containerd_recipe_checks_publish_inputs_before_acquisition(
    tmp_path, fault, monkeypatch
):
    profile = tmp_path / "recipe.yaml"
    mode = fault.split("-")[0] if fault.startswith(("native-", "rust-")) else "jvm"
    source = discover_tool_root() / f"recipes/validate-containerd-{mode}.yaml"
    data = yaml.safe_load(source.read_text())
    server = data["controlPlane"]
    if fault == "registry":
        data["registry"]["repository"] = "127.0.0.1:5000.example.org/other"
    elif fault == "container":
        del server["container"]
    elif fault == "unknown":
        server["build"]["mode"] = fault
    elif fault == "native-builder":
        server["build"]["builder"] = "host"
    elif fault == "rust-listener":
        server["args"].remove("--management-listen=0.0.0.0:8081")
    elif fault == "rust-profile":
        server["build"]["profile"] = "dev"
    elif fault == "rust-config":
        server["config"] = {}
    else:
        server["modules"].remove(fault)
    profile.write_text(yaml.safe_dump(data))
    config = ScenarioConfig(
        workflow="validate",
        backend="containerd",
        functions=["word-stats-java"],
        recipeProfile=profile,
    )
    env = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "vm"}}}
    )
    monkeypatch.setattr(
        "nanolab.plans.validate.provider_for_environment",
        lambda *_: pytest.fail("provider acquired"),
    )
    with pytest.raises(ValueError, match="containerd"):
        build_validate_plan(
            config, RoleBindings({"stack": RecordingExecutor()}), environment=env
        )


@pytest.mark.parametrize("mode", ["jvm", "native", "rust"])
def test_profile_before_vm(monkeypatch, nanofaas_root, mode, tmp_path):
    from nanolab.plans import validate

    recipe = discover_tool_root() / f"recipes/validate-containerd-{mode}.yaml"
    scenario = ScenarioConfig(
        workflow="validate",
        backend="containerd",
        functions=["word-stats-java"],
        recipeProfile=recipe,
    )
    environment = EnvironmentConfig.model_validate(
        {
            "provider": "multipass",
            "roles": {"stack": {"name": "stack"}},
            "containerdMavenRepository": None
            if mode == "rust"
            else str(tmp_path / "m2"),
        }
    )
    if mode == "rust":
        monkeypatch.setattr(
            validate,
            "platform_coordinates",
            lambda *_: pytest.fail("Java provider required"),
        )
    launch = validate.control_plane_resource

    def verify_launch(run, **kwargs):
        assert run.repo_root.name == "distribution"
        assert kwargs["distribution"] in kwargs["requires"]
        return launch(run, **kwargs)

    monkeypatch.setattr(validate, "control_plane_resource", verify_launch)
    executor = RecordingExecutor()
    plan = build_validate_plan(
        scenario,
        RoleBindings({"host": executor, "stack": executor}),
        repo_root=nanofaas_root,
        environment=environment,
        run_dir=tmp_path / "run",
    )
    titles = [entry.task.title for entry in plan.compile().tasks]
    assert "Publish staged recipe in stack VM" in titles
    assert "Acquire rootless containerd test runtime" in titles
    assert not executor.seen
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("mode", ["native", "rust"])
def test_new_runtimes_cannot_use_historical_java_startup(tmp_path, monkeypatch, mode):
    from nanolab.plans.validate import require_validation_inputs

    monkeypatch.delenv("NANOFAAS_FUNCTIONS_ROOT", raising=False)
    config = ScenarioConfig(
        workflow="validate",
        backend="containerd",
        functions=["word-stats-java"],
        recipeProfile=discover_tool_root() / f"recipes/validate-containerd-{mode}.yaml",
    )
    env = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "vm"}}}
    )
    with pytest.raises(ValueError, match="NANOFAAS_FUNCTIONS_ROOT"):
        require_validation_inputs(config, env, tmp_path)


def _async_recipe(tmp_path, *modules):
    """Build an async scenario on a Rust recipe with these modules."""
    source = discover_tool_root() / "recipes/validate-containerd-rust.yaml"
    data = yaml.safe_load(source.read_bytes())
    data["controlPlane"]["modules"] = list(modules)
    recipe = tmp_path / "async.yaml"
    recipe.write_text(yaml.safe_dump(data))
    config = ScenarioConfig(
        workflow="validate",
        backend="container",
        functions=["word-stats-java"],
        recipeProfile=recipe,
        asyncLoad=True,
    )
    return config, EnvironmentConfig(provider="local")


def test_async_recipe_requires_the_queue_module(tmp_path):
    config, environment = _async_recipe(tmp_path, "container-deployment-provider")
    with pytest.raises(ValueError, match="async-queue"):
        require_recipe_environment(config, environment)


def test_async_recipe_accepts_the_queue_module(tmp_path):
    require_recipe_environment(
        *_async_recipe(tmp_path, "container-deployment-provider", "async-queue")
    )
