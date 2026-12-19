"""Contract between NanoLab and the standalone functions repository."""

import json
import os
from pathlib import Path

import pytest
import yaml

from nanolab.application.functions import resolve_function, resolve_function_payloads
from nanolab.config.scenario import ScenarioConfig
from nanolab.functions.catalog import list_functions, resolve_function_definition


def write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def catalog(tmp_path):
    root = tmp_path / "standalone catalog"
    write(
        root / "catalog.yaml",
        {
            "schemaVersion": 1,
            "entries": {
                "demo": {"path": "functions/demo"},
                "warm-echo": {"path": "services/java/warm-echo", "kind": "service"},
            },
        },
    )
    family = root / "functions/demo"
    write(family / "function.yaml", {"name": "demo", "schemaVersion": 1})
    for sdk, runtime in [
        ("bash", "exec"),
        ("java-lite", "java-lite"),
        ("rust", "rust"),
    ]:
        write(
            family / sdk / "deploy.yaml",
            {
                "name": f"registered-{sdk}",
                "catalog": {
                    "family": "demo",
                    "runtime": runtime,
                    "defaultImage": "nanofaas/demo:latest",
                },
                "x-cli": {"build": {"context": ".", "dockerfile": "Dockerfile"}},
            },
        )
        (family / sdk / "Dockerfile").touch()
    write(root / "functions/unlisted/java/deploy.yaml", {})
    return root


def test_catalog_uses_declared_families_and_local_images(catalog, monkeypatch):
    monkeypatch.delenv("NANOFAAS_ROOT", raising=False)
    found = {f.key: f for f in list_functions(catalog)}
    assert set(found) == {
        "demo-java-lite",
        "demo-exec",
        "demo-rust",
        "tool-metrics-echo",
    }
    assert found["demo-exec"].default_image == "127.0.0.1:5000/nanofaas/bash-demo:e2e"
    assert found["demo-java-lite"].example_dir == catalog / "functions/demo/java-lite"


@pytest.mark.parametrize(
    "data",
    [
        "entries: [",
        "schemaVersion: 1\nentries: {}",
        "schemaVersion: 2\nentries: {demo: {path: functions/demo}}",
        "schemaVersion: 1\nentries: {demo: {path: ../outside}}",
        "schemaVersion: 1\nentries: {demo: {path: functions/absent}}",
    ],
)
def test_bad_catalog_never_falls_back_to_legacy_or_fixtures(catalog, data):
    write(catalog / "functions/java/demo/function.yaml", {"name": "legacy"})
    (catalog / "catalog.yaml").write_text(data)
    with pytest.raises(ValueError, match=r"catalog.yaml"):
        list_functions(catalog)


def test_refuse_linked_family_outside_catalog(catalog, tmp_path):
    family = catalog / "functions/demo"
    family.rename(tmp_path / "outside")
    family.symlink_to(tmp_path / "outside", target_is_directory=True)
    with pytest.raises(ValueError, match="demo"):
        list_functions(catalog)


def test_bad_implementation_reports_manifest(catalog):
    write(
        catalog / "functions/demo/bash/deploy.yaml",
        {"catalog": {"runtime": "go", "family": "demo"}},
    )
    with pytest.raises(ValueError, match=r"bash/deploy.yaml"):
        resolve_function_definition("demo-exec", catalog)


def test_implementation_payload_overrides_shared_case_but_not_siblings(catalog):
    family = catalog / "functions/demo"
    write(family / "payloads/a.json", {"input": 1, "expected": "one"})
    write(family / "payloads/b.json", {"input": 2, "expected": "two"})
    write(family / "payloads/performance-small.json", {"cases": []})
    write(family / "bash/payloads/b.json", {"input": 2, "expected": "bash"})
    assert [p.expected for p in resolve_function_payloads("demo-exec", catalog)] == [
        "one",
        "bash",
    ]
    assert [
        p.expected for p in resolve_function_payloads("demo-java-lite", catalog)
    ] == ["one", "two"]


def test_shared_rust_build_preserves_handler_and_prepares_its_own_selection(catalog):
    root = catalog / "functions"
    variant = root / "scan/rust"
    write(root / "scan/function.yaml", {"name": "scan", "schemaVersion": 1})
    write(
        variant / "deploy.yaml",
        {
            "name": "scan-rust",
            "buildFrom": "demo",
            "env": {"FUNCTION_HANDLER": "scan"},
            "catalog": {
                "family": "scan",
                "runtime": "rust",
                "defaultImage": "127.0.0.1:5000/nanofaas/rust-scan:local",
            },
            "x-cli": {
                "build": {"context": "../../demo/rust", "dockerfile": "Dockerfile"}
            },
        },
    )
    path = catalog / "catalog.yaml"
    data = yaml.safe_load(path.read_text())
    data["entries"]["scan"] = {"path": "functions/scan"}
    write(path, data)
    config = ScenarioConfig(
        workflow="validate", backend="container", functions=["scan-rust"]
    )
    fn = resolve_function(config, "scan-rust", source_root=catalog)
    assert fn.name == "scan-rust"
    assert fn.build_argv == (
        "python3",
        str(catalog / "scripts/prepare.py"),
        "scan/rust",
    )
    assert fn.image == "127.0.0.1:5000/nanofaas/rust-scan:local"
    assert fn.image_build_argv == (
        "docker",
        "build",
        "-t",
        fn.image,
        "--build-arg",
        "FUNCTION_HANDLER=scan",
        str(root / "demo/rust"),
    )

    manifest = variant / "deploy.yaml"
    missing = yaml.safe_load(manifest.read_text())
    del missing["env"]
    write(manifest, missing)
    with pytest.raises(ValueError, match=r"FUNCTION_HANDLER.*scan/rust/deploy.yaml"):
        list_functions(catalog)


def test_mismatched_build_context_is_rejected(catalog):
    path = catalog / "functions/demo/bash/deploy.yaml"
    data = yaml.safe_load(path.read_text())
    data["x-cli"]["build"]["context"] = "../../../.."
    write(path, data)
    with pytest.raises(ValueError, match=r"bash/deploy.yaml"):
        list_functions(catalog)


def test_raw_sample_without_expected_output_is_not_a_validation_case(catalog):
    path = catalog / "functions/demo/bash/payloads/raw.json"
    path.parent.mkdir(parents=True)
    path.write_text('"data:image/jpeg;base64,abc"')
    assert resolve_function_payloads("demo-exec", catalog) == ()


def test_generic_registration_names_do_not_collide_across_runtimes(catalog):
    keys = ["demo-exec", "demo-java-lite"]
    for sdk in ("bash", "java-lite"):
        path = catalog / "functions/demo" / sdk / "deploy.yaml"
        data = yaml.safe_load(path.read_text())
        data["name"] = "demo"
        write(path, data)
    config = ScenarioConfig(workflow="validate", backend="container", functions=keys)
    assert [resolve_function(config, k, source_root=catalog).name for k in keys] == keys


def test_local_source_validation_separates_function_builds_from_server(
    catalog, tmp_path, monkeypatch
):
    from sonata_tasks.execution.bindings import RoleBindings

    from nanolab.plans.validate import build_validate_plan
    from tests.plans.test_validate import RecordingExecutor, _argv

    server = tmp_path / "server"
    server.mkdir()
    monkeypatch.setenv("NANOFAAS_FUNCTIONS_ROOT", str(catalog))
    config = ScenarioConfig(
        workflow="validate", backend="container", functions=["demo-java-lite"]
    )
    plan = build_validate_plan(
        config,
        RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
        repo_root=server,
    )
    project = catalog / "functions/demo/java-lite"
    assert _argv(plan, "Build application artifact: registered-java-lite") == (
        str(project / "gradlew"),
        "-p",
        str(project),
        "installDist",
        "--quiet",
    )
    assert _argv(plan, "Build image registered-java-lite")[-1] == str(project)


@pytest.mark.parametrize("backend", ["container", "k8s"])
def test_source_cli_reads_the_catalog_separately_from_the_java_build(
    catalog, tmp_path, monkeypatch, backend
):
    from sonata_tasks.execution.bindings import RoleBindings

    from nanolab.plans.cli import build_cli_plan
    from tests.plans.test_validate import RecordingExecutor, _argv

    server = tmp_path / "server"
    server.mkdir()
    monkeypatch.setenv("NANOFAAS_FUNCTIONS_ROOT", str(catalog))
    executor = RecordingExecutor()
    plan = build_cli_plan(
        ScenarioConfig(workflow="cli", backend=backend, functions=["demo-java-lite"]),
        RoleBindings({"host": executor, "stack": executor}),
        endpoint="http://stack.example" if backend == "k8s" else None,
        repo_root=server,
    )
    titles = [unit.task.title for unit in plan.compile().tasks]
    assert "Acquire registered-java-lite" in titles
    if backend == "container":
        project = catalog / "functions/demo/java-lite"
        assert _argv(plan, "Build application artifact:")[0] == str(project / "gradlew")
        assert _argv(plan, "Build image registered-java-lite")[-1] == str(project)
        assert _argv(plan, "Build local control plane")[0] == "./gradlew"
    else:
        assert not any(title.startswith("Build image") for title in titles)
    assert not executor.seen


@pytest.mark.parametrize("prebuilt", [False, True])
def test_local_loadtest_resolves_source_and_payload_without_java_functions(
    catalog, tmp_path, monkeypatch, prebuilt
):
    from sonata_tasks.execution.bindings import RoleBindings

    from nanolab.config.environment import EnvironmentConfig
    from nanolab.plans import loadtest
    from tests.plans.test_loadtest import NoopPrometheus, RecordingExecutor
    from tests.plans.test_validate import _argv

    server = tmp_path / "server"
    server.mkdir()
    monkeypatch.delenv("NANOFAAS_ROOT", raising=False)
    monkeypatch.setenv("NANOFAAS_FUNCTIONS_ROOT", str(catalog))
    corpus = catalog / "functions/demo/payloads/performance-medium.json"
    executor = RecordingExecutor()
    requests = []
    compile_workflow = loadtest.build_loadtest_workflow

    def capture(request, *args, **kwargs):
        requests.append(request)
        return compile_workflow(request, *args, **kwargs)

    monkeypatch.setattr(loadtest, "build_loadtest_workflow", capture)

    def build():
        return loadtest.build_loadtest_plan(
            ScenarioConfig(
                workflow="loadtest",
                backend="container",
                functions=["demo-exec"],
                concurrencyControl=True,
                payloadProfile="medium",
            ),
            EnvironmentConfig(provider="local"),
            RoleBindings({"host": executor, "stack": executor}),
            repo_root=server,
            run_dir=tmp_path / "run",
            control_plane_url="http://127.0.0.1:8080",
            prometheus_client=NoopPrometheus(),
            prebuilt_function_images={"demo-exec": "registry/override:chosen"}
            if prebuilt
            else None,
        )

    with pytest.raises(FileNotFoundError, match=r"demo/payloads/performance-medium"):
        build()
    write(corpus, {"cases": []})
    plan = build()
    titles = [unit.task.title for unit in plan.compile().tasks]
    if prebuilt:
        assert requests[0].functions[0].image == "registry/override:chosen"
        assert not any(title.startswith("Build image") for title in titles)
    else:
        assert _argv(plan, "Build image registered-bash") == (
            "docker",
            "build",
            "-t",
            "127.0.0.1:5000/nanofaas/bash-demo:e2e",
            str(catalog / "functions/demo/bash"),
        )
    assert not executor.seen


def test_standalone_loadtest_rejects_a_linked_performance_corpus(catalog, tmp_path):
    from nanolab.application.loadtest_policy import payload_corpus_path

    sample = tmp_path / "outside.json"
    write(sample, {"cases": []})
    payload = catalog / "functions/demo/payloads/performance-medium.json"
    payload.parent.mkdir()
    payload.symlink_to(sample)
    config = ScenarioConfig(
        workflow="loadtest",
        backend="container",
        functions=["demo-exec"],
        concurrencyControl=True,
        payloadProfile="medium",
    )
    with pytest.raises(ValueError, match=r"performance-medium.json"):
        payload_corpus_path(config, catalog, "demo-exec")


def test_missing_explicit_index_is_not_a_legacy_request(tmp_path, monkeypatch):
    from sonata_tasks.execution.bindings import RoleBindings

    from nanolab.plans.validate import build_validate_plan
    from tests.plans.test_validate import RecordingExecutor

    monkeypatch.setenv("NANOFAAS_FUNCTIONS_ROOT", str(tmp_path))
    write(tmp_path / "functions/java/demo/function.yaml", {"name": "old"})
    config = ScenarioConfig(
        workflow="validate", backend="container", functions=["demo-java"]
    )
    with pytest.raises(ValueError, match=r"NANOFAAS_FUNCTIONS_ROOT.*catalog.yaml"):
        build_validate_plan(
            config,
            RoleBindings({"host": RecordingExecutor(), "stack": RecordingExecutor()}),
            repo_root=tmp_path,
        )


def test_pinned_inventory_matches_historical_checkout(nanofaas_root):
    from nanolab.application.loadtest_policy import payload_corpus_path

    configured = os.environ.get("NANOLAB_TEST_FUNCTIONS_ROOT")
    if not configured:
        pytest.skip("set NANOLAB_TEST_FUNCTIONS_ROOT for the paired inventory check")
    standalone = Path(configured)
    assert (standalone / "catalog.yaml").is_file()
    old = {f.key: f for f in list_functions(nanofaas_root) if f.runtime != "fixture"}
    new = {f.key: f for f in list_functions(standalone) if f.runtime != "fixture"}
    assert len(old) == 42
    assert old.keys() == new.keys()
    for family in ("word-stats", "json-transform", "roman-numeral"):
        key = f"{family}-java"
        for size in ("small", "medium", "large"):
            config = ScenarioConfig(
                workflow="loadtest",
                backend="container",
                functions=[key],
                concurrencyControl=True,
                payloadProfile=size,
            )
            sample = payload_corpus_path(config, standalone, key)
            legacy = (
                nanofaas_root
                / "functions/test-data"
                / family
                / f"performance-{size}.json"
            )
            assert sample is not None and sample.read_bytes() == legacy.read_bytes()
    for key, before in old.items():
        after = new[key]
        assert (
            after.family,
            after.runtime,
            after.default_image,
            after.default_payload_file,
        ) == (
            before.family,
            before.runtime,
            before.default_image,
            before.default_payload_file,
        ), key
        assert resolve_function_payloads(key, standalone) == resolve_function_payloads(
            key, nanofaas_root
        ), key
    assert (
        len(
            {
                f.standalone.context
                for f in new.values()
                if f.standalone and f.key.startswith("one-shot-")
            }
        )
        == 1
    )


@pytest.mark.parametrize("provider", ["multipass", "local"])
@pytest.mark.parametrize("fault", [None, "dirty", "different-pin", "no-bom"])
def test_k8s_catalog_is_bound_to_platform_before_acquisition(
    tmp_path, catalog, monkeypatch, provider, fault
):
    import subprocess

    from sonata_tasks.execution.bindings import RoleBindings

    from nanolab.config.environment import EnvironmentConfig
    from nanolab.plans.validate import build_validate_plan
    from nanolab.tasks.recipes.kubernetes import RecipeKubernetesImageCheckTask
    from nanolab.workspace.paths import discover_tool_root
    from tests.plans.test_validate import RecordingExecutor

    def git(*args):
        return subprocess.check_output(
            [
                "git",
                "-C",
                str(catalog),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.org",
                *args,
            ],
            text=True,
        ).strip()

    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "Pin test inventory")
    revision = git("rev-parse", "HEAD")
    if fault == "different-pin":
        revision = "0" * 40
    if fault == "dirty":
        (catalog / "functions/demo/java-lite/Dockerfile").write_text("changed")
    platform = tmp_path / "platform"
    platform.mkdir()
    pins = {
        role: {"git": f"https://example.org/{role}", "rev": revision, "version": "1"}
        for role in ("java", "functions", "sdks")
    }
    if fault != "no-bom":
        write(platform / "bom.yaml", {"sources": pins})
    from nanolab.plans import validate

    resource_name = (
        "assembled_recipe_distribution_resource"
        if provider == "local"
        else "remote_recipe_distribution_resource"
    )
    original = getattr(validate, resource_name)
    received = []

    def capture(**kwargs):
        received.append(kwargs.get("platform_sources"))
        return original(**kwargs)

    monkeypatch.setattr(validate, resource_name, capture)
    monkeypatch.setenv("NANOFAAS_FUNCTIONS_ROOT", str(catalog))
    profile = tmp_path / "k8s.yaml"
    recipe = yaml.safe_load(
        (discover_tool_root() / "recipes/validate-k8s-jvm.yaml").read_text()
    )
    recipe["functions"][0].update(name="demo", sdk="java-lite")
    profile.write_text(yaml.safe_dump(recipe))
    config = ScenarioConfig(
        workflow="validate",
        backend="k8s",
        functions=["demo-java-lite"],
        recipeProfile=profile,
    )
    env = EnvironmentConfig.model_validate(
        {"provider": provider, "roles": {"stack": {"name": "test-stack"}}}
        if provider == "multipass"
        else {"provider": "local"}
    )
    executor = RecordingExecutor()

    def compile_plan():
        return build_validate_plan(
            config,
            RoleBindings({"host": executor, "stack": executor}),
            repo_root=platform,
            environment=env,
            run_dir=tmp_path / "run",
        ).compile()

    if fault:
        with pytest.raises(ValueError, match=r"bom\.yaml"):
            compile_plan()
    else:
        tasks = [step.task for step in compile_plan().tasks]
        assert received == [pins]
        assert any(
            t.title == "Verify Kubernetes recipe image fn-registered-java-lite"
            for t in tasks
        )
        assert any(
            isinstance(t, RecipeKubernetesImageCheckTask)
            and t.title == "Verify Kubernetes recipe image fn-k8s-sync-queue"
            and t.component == ("service", "warm-echo", "java")
            for t in tasks
        )
        assert not any(t.title.startswith("Build application artifact") for t in tasks)
    assert not executor.seen
    assert not (tmp_path / "run").exists()


def test_containerd_platform_plan_registers_from_catalog_and_pins_java(
    tmp_path, catalog, monkeypatch
):
    import subprocess

    from sonata_tasks.execution.bindings import RoleBindings

    from nanolab.config.environment import EnvironmentConfig
    from nanolab.plans import validate
    from nanolab.workspace.paths import discover_tool_root
    from tests.plans.test_validate import RecordingExecutor

    def commit(root):
        def git(*args):
            return subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "user.name=Tests",
                    "-c",
                    "user.email=test@example.org",
                    *args,
                ],
                text=True,
            ).strip()

        git("init", "-q")
        git("add", ".")
        git("commit", "-qm", "Pin inputs")
        return git("rev-parse", "HEAD")

    java = tmp_path / "java"
    manifest = java / "deploy/containerd-rootless/dependencies.env"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        "CONTAINERD_JAVA_COORD=io.github.nanofaas:containerd-java:0.26.0\n"
        "CONTAINERD_JAVA_CNI_COORD=io.github.nanofaas:containerd-java-cni:0.26.0\n"
        "LIBCNI_JAVA_COORD=io.github.nanofaas:libcni-java:0.25.0\n"
    )
    pins = {
        role: {"rev": rev, "git": f"https://example.org/{role}", "version": "1"}
        for role, rev in (
            ("java", commit(java)),
            ("functions", commit(catalog)),
            ("sdks", "a" * 40),
        )
    }
    platform = tmp_path / "platform"
    platform.mkdir()
    write(platform / "bom.yaml", {"sources": pins})
    monkeypatch.setenv("NANOFAAS_FUNCTIONS_ROOT", str(catalog))
    monkeypatch.delenv("NANOFAAS_JAVA_ROOT", raising=False)
    profile = tmp_path / "containerd.yaml"
    recipe = yaml.safe_load(
        (discover_tool_root() / "recipes/validate-containerd-jvm.yaml").read_text()
    )
    recipe["functions"][0].update(name="demo", sdk="java-lite")
    profile.write_text(yaml.safe_dump(recipe))
    config = ScenarioConfig(
        workflow="validate",
        backend="containerd",
        functions=["demo-java-lite"],
        recipeProfile=profile,
    )
    env = EnvironmentConfig.model_validate(
        {
            "provider": "multipass",
            "roles": {"stack": {"name": "vm"}},
            "containerdMavenRepository": str(tmp_path),
        }
    )
    executor = RecordingExecutor()
    captured = []
    original = validate.remote_recipe_distribution_resource

    def capture(**kwargs):
        captured.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(validate, "remote_recipe_distribution_resource", capture)
    with pytest.raises(ValueError, match="NANOFAAS_JAVA_ROOT"):
        validate.require_validation_inputs(config, env, platform)
    monkeypatch.setenv("NANOFAAS_JAVA_ROOT", str(java))
    validate.build_validate_plan(
        config,
        RoleBindings({"host": executor, "stack": executor}),
        repo_root=platform,
        environment=env,
        run_dir=tmp_path / "run",
    ).compile()
    assert captured[0]["functions"] == (("demo", "java-lite"),)
    assert captured[0]["platform_sources"] == pins
    assert not executor.seen
