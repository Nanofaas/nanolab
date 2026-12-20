from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from sonata_engine import TaskInputs
from sonata_tasks.execution.models import CommandTaskSpec, TaskResult

from nanolab.tasks.recipes.workflow import (
    AssembleRecipeTask,
    PublishRecipeTask,
    read_distribution,
    recipe_distribution_resource,
    require_validation_distribution,
)
from nanolab.workspace.recipe import RecipeRun


def _write_recipe(recipe: Path) -> None:
    recipe.write_text(
        "schemaVersion: 3\nname: test\n"
        "registry: {repository: '127.0.0.1:5000/nanofaas', tag: 'base'}\n"
        "controlPlane:\n"
        "  modules: [build-metadata, container-deployment-provider]\n"
        "  build: {mode: jvm, variant: recipe-v2-jvm}\n"
        "  container: {image: control-plane}\n"
    )


def _report(recipe: Path, tag: str, status: str) -> dict[str, Any]:
    image = {
        "reference": f"127.0.0.1:5000/nanofaas/control-plane:{tag}",
        "id": "sha256:abc",
        "status": status,
    }
    if status == "published":
        image["digest"] = "sha256:def"
    return {
        "schemaVersion": 2,
        "recipe": {
            "name": "test",
            "sha256": hashlib.sha256(recipe.read_bytes()).hexdigest(),
            "schemaVersion": 3,
        },
        "tag": tag,
        "source": {"revision": "123", "dirty": True},
        "modules": ["build-metadata", "container-deployment-provider"],
        "components": [
            {
                "kind": "control-plane",
                "name": "control-plane",
                "sdk": "java",
                "mode": "jvm",
                "variant": "recipe-v2-jvm",
                "optimization": "c2",
                "image": image,
            }
        ],
    }


class _Executor:
    def __init__(
        self, report: Path, data: dict[str, Any], *, fail: bool = False
    ) -> None:
        self.report = report
        self.data = data
        self.fail = fail
        self.specs: list[CommandTaskSpec] = []

    def binding_key(self, role: str) -> str:
        return role

    def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
        self.specs.append(task)
        self.report.parent.mkdir(parents=True, exist_ok=True)
        self.report.write_text(json.dumps(self.data))
        return TaskResult(
            task_id="",
            status="failed" if self.fail else "passed",
            return_code=1 if self.fail else 0,
        )


@pytest.mark.parametrize(
    ("task_type", "target", "status"),
    [
        (AssembleRecipeTask, "assembleRecipe", "built"),
        (PublishRecipeTask, "publishRecipe", "published"),
    ],
)
def test_recipe_task_runs_one_gradle_target(
    tmp_path: Path, task_type, target: str, status: str
) -> None:
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    run = RecipeRun(tmp_path / "source", recipe, tmp_path / "output", "run-1")
    # The receipt prepare_recipe_run writes; the report must name its source.
    (tmp_path / "recipe-inputs.json").write_text(
        json.dumps({"revision": "123", "patchSha256": "edits"})
    )
    executor = _Executor(
        run.output_dir / "distribution.json", _report(recipe, run.tag, status)
    )

    distribution = task_type(run, executor=executor).run(TaskInputs.empty()).value

    assert distribution is not None
    assert distribution.control_plane().image.id == "sha256:abc"
    assert (run.output_dir.parent / "gradle.log").is_file()
    assert len(executor.specs) == 1
    assert executor.specs[0].argv[1] == target
    assert executor.specs[0].options.cwd == run.source_dir
    assert f"-Precipe={recipe}" in executor.specs[0].argv
    assert f"-PrecipeTag={run.tag}" in executor.specs[0].argv
    assert f"-PrecipeOutput={run.output_dir}" in executor.specs[0].argv


@pytest.mark.parametrize(
    ("published", "status", "digest"),
    [
        (False, "published", "sha256:def"),
        (True, "built", None),
        (True, "published-unverified", None),
        (True, "failed", None),
    ],
)
def test_report_rejects_wrong_image_status(
    tmp_path: Path, published: bool, status: str, digest: str | None
) -> None:
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    data = _report(recipe, "run-1", status)
    image = data["components"][0]["image"]
    if digest is None:
        image.pop("digest", None)
    report = tmp_path / "distribution.json"
    report.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="status"):
        read_distribution(report, recipe=recipe, tag="run-1", published=published)


def test_failed_command_cannot_return_stale_report(tmp_path: Path) -> None:
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    run = RecipeRun(tmp_path / "source", recipe, tmp_path / "output", "run-1")
    executor = _Executor(
        run.output_dir / "distribution.json",
        _report(recipe, run.tag, "published"),
        fail=True,
    )
    with pytest.raises(RuntimeError, match="failed"):
        PublishRecipeTask(run, executor=executor).run(TaskInputs.empty())


@pytest.mark.parametrize("mutation", ["mode", "variant", "modules", "image-tag"])
def test_report_rejects_identity_not_declared_by_recipe(
    tmp_path: Path, mutation: str
) -> None:
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    data = _report(recipe, "run-1", "published")
    control_plane = data["components"][0]
    if mutation == "mode":
        control_plane["mode"] = "native"
    elif mutation == "variant":
        control_plane["variant"] = "wrong"
    elif mutation == "modules":
        data["modules"].append("unexpected")
    else:
        control_plane["image"]["reference"] = (
            "127.0.0.1:5000/nanofaas/control-plane:old-tag"
        )
    report = tmp_path / "distribution.json"
    report.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="recipe"):
        read_distribution(report, recipe=recipe, tag="run-1", published=True)


def test_report_accepts_container_function_selected_by_recipe(tmp_path: Path) -> None:
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    recipe.write_text(
        recipe.read_text()
        + "functions:\n"
        + "  - {name: parser, sdk: python, container: {image: parser-python}}\n"
    )
    data = _report(recipe, "run-1", "published")
    data["components"].append(
        {
            "kind": "function",
            "name": "parser",
            "sdk": "python",
            "mode": "container",
            "image": {
                "reference": "127.0.0.1:5000/nanofaas/parser-python:run-1",
                "id": "sha256:parser",
                "status": "published",
                "digest": "sha256:parser-digest",
            },
        }
    )
    report = tmp_path / "distribution.json"
    report.write_text(json.dumps(data))

    distribution = read_distribution(report, recipe=recipe, tag="run-1", published=True)

    assert distribution.function("parser", "python").mode == "container"


def test_kubernetes_required_modules_are_checked(tmp_path: Path) -> None:
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    data = _report(recipe, "run-1", "built")
    report = tmp_path / "distribution.json"
    report.write_text(json.dumps(data))
    distribution = read_distribution(
        report, recipe=recipe, tag="run-1", published=False
    )
    with pytest.raises(ValueError, match="modules"):
        require_validation_distribution(
            distribution,
            functions=(),
            required_modules=frozenset({"build-metadata", "k8s-deployment-provider"}),
        )


@pytest.mark.parametrize(
    "modules",
    [
        [
            "container-deployment-provider",
            "autoscaler",
            "async-queue",
            "build-metadata",
        ],
        ["container-deployment-provider", "autoscaler", "build-metadata"],
        ["container-deployment-provider", "async-queue", "build-metadata"],
        [
            "container-deployment-provider",
            "autoscaler",
            "async-queue",
            "build-metadata",
            "sync-queue",
        ],
    ],
)
def test_loadtest_requires_exact_modules(tmp_path: Path, modules: list[str]) -> None:
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    recipe.write_text(
        recipe.read_text().replace(
            "[build-metadata, container-deployment-provider]", str(modules)
        )
    )
    data = _report(recipe, "run-1", "published")
    data["modules"] = modules
    report = tmp_path / "distribution.json"
    report.write_text(json.dumps(data))
    distribution = read_distribution(report, recipe=recipe, tag="run-1", published=True)
    expected = frozenset(
        {"container-deployment-provider", "autoscaler", "async-queue", "build-metadata"}
    )

    if set(modules) == expected:
        require_validation_distribution(
            distribution, functions=(), required_modules=expected, exact_modules=True
        )
    else:
        with pytest.raises(ValueError, match="modules"):
            require_validation_distribution(
                distribution,
                functions=(),
                required_modules=expected,
                exact_modules=True,
            )


def test_published_resource_accepts_exact_module_contract(tmp_path: Path) -> None:
    resource = recipe_distribution_resource(
        source=tmp_path,
        recipe=tmp_path / "recipe.yaml",
        run_dir=tmp_path / "run",
        tag="run-1",
        executor=_Executor(tmp_path / "report.json", {}),
        functions=(),
        exact_modules=True,
    )

    assert resource.title.startswith("Publish recipe")


@pytest.mark.parametrize("change", ["tag", "profile-hash"])
def test_published_report_rejects_stale_identity(tmp_path: Path, change: str) -> None:
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    data = _report(recipe, "run-1", "published")
    if change == "tag":
        data["tag"] = "prior-run"
    else:
        data["recipe"]["sha256"] = "prior-profile"
    report = tmp_path / "distribution.json"
    report.write_text(json.dumps(data))

    with pytest.raises(ValueError, match=r"tag|hash"):
        read_distribution(report, recipe=recipe, tag="run-1", published=True)


def test_published_report_rejects_different_selected_function(tmp_path: Path) -> None:
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    data = _report(recipe, "run-1", "published")
    report = tmp_path / "distribution.json"
    report.write_text(json.dumps(data))
    distribution = read_distribution(report, recipe=recipe, tag="run-1", published=True)

    with pytest.raises(ValueError, match="functions"):
        require_validation_distribution(
            distribution,
            functions=(("word-stats", "java"),),
        )


def test_recipe_command_forwards_explicit_native_builder_limits():
    from nanolab.tasks.recipes.workflow import recipe_command

    argv = recipe_command(
        "publishRecipe",
        recipe="/profiles/native.yaml",
        output="/out/native",
        tag="recipe-test",
        native_build_memory="4g",
        native_parallelism=2,
    )
    assert argv == (
        "./gradlew",
        "publishRecipe",
        "-Precipe=/profiles/native.yaml",
        "-PrecipeTag=recipe-test",
        "-PrecipeOutput=/out/native",
        "-PnativeBuildMemory=4g",
        "-PnativeParallelism=2",
        "--no-daemon",
    )


def test_distribution_preserves_native_build_evidence(tmp_path):
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    recipe.write_text(recipe.read_text().replace("mode: jvm", "mode: native"))
    data = _report(recipe, "recipe-test", "published")
    component = data["components"][0]
    component["mode"] = "native"
    component["optimization"] = "3"
    component["native"] = {
        "builder": "host",
        "optimization": "3",
        "gc": "serial",
        "monitoring": [],
    }
    report = tmp_path / "distribution.json"
    report.write_text(json.dumps(data))
    distribution = read_distribution(
        report, recipe=recipe, tag="recipe-test", published=True
    )
    assert distribution.control_plane().native == {
        "builder": "host",
        "optimization": "3",
        "gc": "serial",
        "monitoring": [],
    }


@pytest.mark.parametrize(
    ("args", "optimization"),
    [
        (["-Xint"], "interpreted"),
        (["-XX:TieredStopAtLevel=1"], "c1"),
        ([], "c2"),
        (["-Xint", "-XX:TieredStopAtLevel=1"], "interpreted"),
        (["-Xint", "-Xmixed"], "c2"),
        (["-Xmixed", "-Xint"], "interpreted"),
        (["-Xint", "-Xcomp"], "c2"),
        (["-XX:TieredStopAtLevel=1", "-XX:TieredStopAtLevel=4"], "c2"),
    ],
)
def test_jvm_metadata_matches_effective_execution_mode(tmp_path, args, optimization):
    import yaml

    from nanolab.images.control_plane_variants import (
        ControlPlaneVariant,
        jvm_optimization,
    )

    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    profile = yaml.safe_load(recipe.read_text())
    profile["controlPlane"]["jvm"] = {"args": args}
    recipe.write_text(yaml.safe_dump(profile))
    data = _report(recipe, "test", "built")
    data["components"][0]["optimization"] = optimization
    report = tmp_path / "distribution.json"
    report.write_text(json.dumps(data))
    result = read_distribution(report, recipe=recipe, tag="test", published=False)
    assert result.control_plane().optimization == optimization
    variant = ControlPlaneVariant(
        "test", "test", "test", {"JVM_TUNING": " ".join(args)}
    )
    assert jvm_optimization(variant) == optimization
    if optimization == "interpreted":
        data["components"][0]["optimization"] = "c2"
        report.write_text(json.dumps(data))
        with pytest.raises(ValueError, match="metadata differs"):
            read_distribution(report, recipe=recipe, tag="test", published=False)


@pytest.mark.parametrize(
    ("source", "accepted"),
    [
        ({"revision": "123", "dirty": True}, True),
        ({"revision": "456", "dirty": True}, False),
        ({"revision": "123", "dirty": False}, False),
        (None, False),
    ],
)
def test_a_report_is_bound_to_the_source_its_run_staged(
    tmp_path: Path, source: dict[str, Any] | None, accepted: bool
) -> None:
    """A report from other sources must not pass for this run's build."""
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    data = _report(recipe, "run-1", "built")
    data["source"] = source
    report = tmp_path / "distribution.json"
    report.write_text(json.dumps(data))
    expected = {"revision": "123", "dirty": True}

    if accepted:
        read_distribution(
            report,
            recipe=recipe,
            tag="run-1",
            published=False,
            expected_source=expected,
        )
    else:
        with pytest.raises(ValueError, match="source differs"):
            read_distribution(
                report,
                recipe=recipe,
                tag="run-1",
                published=False,
                expected_source=expected,
            )


@pytest.mark.parametrize(
    "fault", [None, "server", "function", "service", "sdk", "dirty", "missing"]
)
def test_platform_validation_binds_images_to_component_pins(tmp_path, fault):
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    with recipe.open("a") as out:
        out.write(
            "functions: [{name: demo, sdk: java, "
            "build: {mode: jvm}, container: {image: demo}}]\n"
            "services: [{name: warm-echo, sdk: java, "
            "build: {mode: jvm}, container: {image: echo}}]\n"
        )
    data = _report(recipe, "run-1", "built")
    pins = {
        role: {
            "rev": role + "-sha",
            "git": f"https://example.org/{role}",
            "version": "1",
        }
        for role in ("java", "functions", "sdks")
    }

    def source(role):
        return {
            "revision": pins[role]["rev"],
            "origin": pins[role]["git"],
            "version": "1",
            "dirty": False,
        }

    server = data["components"][0]
    server["source"] = source("java")
    for kind, name, image in (
        ("function", "demo", "demo"),
        ("service", "warm-echo", "echo"),
    ):
        data["components"].append(
            {
                "kind": kind,
                "name": name,
                "sdk": "java",
                "mode": "jvm",
                "source": source("functions"),
                "sdkSource": source("sdks"),
                "image": {
                    "reference": f"127.0.0.1:5000/nanofaas/{image}:run-1",
                    "id": f"sha256:{image}",
                    "status": "built",
                },
            }
        )
    _, fn, svc = data["components"]
    if fault == "dirty":
        fn["source"]["dirty"] = True
    elif fault == "missing":
        del svc["source"]
    elif fault == "sdk":
        svc["sdkSource"]["revision"] = "other"
    elif fault:
        {"server": server, "function": fn, "service": svc}[fault]["source"][
            "revision"
        ] = "other"
    path = tmp_path / "distribution.json"
    path.write_text(json.dumps(data))
    dist = read_distribution(path, recipe=recipe, tag="run-1", published=False)

    def check():
        require_validation_distribution(
            dist,
            functions=(("demo", "java"),),
            services=(("warm-echo", "java"),),
            platform_sources=pins,
        )

    if fault:
        with pytest.raises(ValueError, match="source"):
            check()
    else:
        check()


@pytest.mark.parametrize(
    "source",
    [
        {},
        {"revision": "java-sha"},
        {"dirty": False},
        {"revision": "java-sha", "dirty": 0},
    ],
)
def test_incomplete_server_source_cannot_disable_metadata_checks(tmp_path, source):
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    data = _report(recipe, "run-1", "built")
    data["components"][0]["source"] = source
    path = tmp_path / "distribution.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="source"):
        read_distribution(path, recipe=recipe, tag="run-1", published=False)


@pytest.mark.parametrize("version", [None, 1, 2, 3.0, "3", True])
@pytest.mark.parametrize("location", ["profile", "identity", "distribution"])
def test_recipe_and_distribution_versions_are_independent(tmp_path, version, location):
    import yaml

    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    if location == "profile":
        profile = yaml.safe_load(recipe.read_text())
        profile["schemaVersion"] = version
        recipe.write_text(yaml.safe_dump(profile))
    data = _report(recipe, "run-1", "published")
    if location == "identity":
        data["recipe"]["schemaVersion"] = version
    elif location == "distribution":
        data["schemaVersion"] = 3 if version == 2 else version
    report = tmp_path / "distribution.json"
    report.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="schemaVersion"):
        read_distribution(report, recipe=recipe, tag="run-1", published=True)
