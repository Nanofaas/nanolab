"""Heap builds must only execute against pinned, owned inputs."""

from pathlib import Path

import pytest

from nanolab.functions.catalog import configured_functions_root
from nanolab.tasks.soak.build_observation import BuildObservationCapture
from nanolab.workspace.git import git_output
from tests.soak.test_images import plan


@pytest.mark.nanofaas
def test_heap_catalog_isolated_and_instrumented(tmp_path):
    from nanolab.tasks.soak.images import bind_catalog_recipe
    from nanolab.workspace.recipe import stage_catalog

    catalog = configured_functions_root()
    assert catalog
    revision = git_output(catalog, "rev-parse", "HEAD").decode().strip()
    for recipe in plan():
        if recipe.role == "control-plane":
            continue
        work = stage_catalog(catalog, tmp_path / recipe.role, revision=revision)
        bound = bind_catalog_recipe(recipe, catalog, work, revision)
        capture = BuildObservationCapture(
            bound,
            tmp_path / (recipe.role + ".json"),
            work,
            source_fingerprint="fixture",
            artifact_limit_bytes=1024**2,
        )
        effective = capture.prepare()
        assert effective.bake and effective.prerequisite_argv
        target = next(iter(effective.bake["target"].values()))
        assert Path(target["context"]).is_relative_to(work)
        assert str(catalog) not in str(effective)
        assert bound.recipe_fingerprint != recipe.recipe_fingerprint
        if recipe.variant == "default":
            assert effective.prerequisite_argv[0] == "python3"
            assert "NODE_OPTIONS" in target["dockerfile-inline"]
        else:
            assert Path(effective.prerequisite_argv[0]).is_relative_to(work)
            assert "--init-script" in effective.prerequisite_argv
    with pytest.raises(ValueError, match="revision"):
        stage_catalog(catalog, tmp_path / "wrong", revision="0" * 40)


def test_node_setup_rejects_an_unbound_script(tmp_path):
    from dataclasses import replace

    from tests.soak.test_build_observation import recipe_for

    work = tmp_path / "work"
    work.mkdir()
    original = recipe_for(work, "default")
    recipe = replace(
        original,
        prerequisite_argv=("python3", "/external/prepare.py", "example/javascript"),
    )
    capture = BuildObservationCapture(
        recipe,
        tmp_path / "metadata.json",
        work,
        source_fingerprint="fixture",
        artifact_limit_bytes=1024**2,
    )
    with pytest.raises(ValueError, match="preparation command"):
        capture.prepare()


def test_catalog_prerequisite_symlink_cannot_escape(tmp_path):
    from dataclasses import replace

    from nanolab.tasks.soak.images import bind_catalog_recipe
    from tests.soak.test_build_observation import recipe_for

    work = tmp_path / "work"
    work.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    (work / "scripts").symlink_to(external, target_is_directory=True)
    (external / "prepare.py").touch()
    original = recipe_for(work, "default")
    recipe = replace(
        original,
        prerequisite_argv=(
            "python3",
            "/catalog/scripts/prepare.py",
            "example/javascript",
        ),
    )
    with pytest.raises(ValueError, match="escapes"):
        bind_catalog_recipe(recipe, Path("/catalog"), work, "pinned")


@pytest.mark.parametrize("variant", ["jvm", "native-o3"])
def test_staged_build_preserves_requested_recipe(tmp_path, monkeypatch, variant):
    import json

    from nanolab.tasks.soak import builds
    from tests.soak.test_builds import synthetic_build

    workflow, output, source, _ = synthetic_build(
        tmp_path, monkeypatch, variant, catalog=tmp_path / "catalog"
    )
    monkeypatch.setattr(builds, "git_output", lambda *_: b"frozen")

    def stage(root, destination, *, revision):
        assert revision == "frozen"
        return builds.materialize_snapshot(source, destination)

    monkeypatch.setattr(builds, "stage_catalog", stage)
    workflow.run()
    receipt = json.loads((output / "build-0.json").read_text())
    assert receipt["original_recipe_fingerprint"] == "planned-recipe"
    assert receipt["recipe_fingerprint"] != "planned-recipe"
