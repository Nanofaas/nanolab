from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from nanolab.workspace.recipe import prepare_recipe_run


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def test_prepare_recipe_run_preserves_tracked_changes(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q")
    _git(source, "config", "user.email", "test@example.com")
    _git(source, "config", "user.name", "Test")
    (source / "name with spaces").write_text("before")
    executable = source / "run.sh"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    (source / "deleted.txt").write_text("delete")
    _git(source, "add", ".")
    _git(source, "commit", "-qm", "initial")
    (source / "name with spaces").write_text("after")
    (source / "deleted.txt").unlink()
    executable.write_text("#!/bin/sh\nexit 1\n")
    recipe = tmp_path / "profile.yaml"
    recipe.write_text("schemaVersion: 3\n")
    before = _git(source, "status", "--porcelain")

    run = prepare_recipe_run(source, recipe, tmp_path / "run", "run-1")

    assert (run.source_dir / "name with spaces").read_text() == "after"
    assert not (run.source_dir / "deleted.txt").exists()
    assert os.access(run.source_dir / "run.sh", os.X_OK)
    assert run.recipe.read_bytes() == recipe.read_bytes()
    assert _git(source, "status", "--porcelain") == before
    assert _git(run.source_dir, "rev-parse", "HEAD") == _git(
        source, "rev-parse", "HEAD"
    )


def test_prepare_recipe_run_rejects_different_inputs_on_retry(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q")
    _git(source, "config", "user.email", "test@example.com")
    _git(source, "config", "user.name", "Test")
    (source / "tracked").write_text("one")
    _git(source, "add", ".")
    _git(source, "commit", "-qm", "initial")
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("schemaVersion: 3\n")
    run_dir = tmp_path / "run"
    first = prepare_recipe_run(source, recipe, run_dir, "run-1")
    assert prepare_recipe_run(source, recipe, run_dir, "run-1") == first
    recipe.write_text("schemaVersion: 1\n")
    with pytest.raises(ValueError, match="different inputs"):
        prepare_recipe_run(source, recipe, run_dir, "run-1")


def test_prepare_recipe_run_rejects_symlink_outside_source(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q")
    _git(source, "config", "user.email", "test@example.com")
    _git(source, "config", "user.name", "Test")
    (source / "external").symlink_to(tmp_path / "outside", target_is_directory=True)
    _git(source, "add", ".")
    _git(source, "commit", "-qm", "initial")
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("schemaVersion: 3\n")
    with pytest.raises(ValueError, match="symlink"):
        prepare_recipe_run(source, recipe, tmp_path / "run", "run-1")


def test_prepare_recipe_run_rejects_new_tracked_external_symlink(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q")
    _git(source, "config", "user.email", "test@example.com")
    _git(source, "config", "user.name", "Test")
    (source / "tracked").write_text("safe")
    _git(source, "add", "tracked")
    _git(source, "commit", "-qm", "initial")
    (source / "new-link").symlink_to(tmp_path / "outside", target_is_directory=True)
    _git(source, "add", "new-link")
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("schemaVersion: 3\n")
    with pytest.raises(ValueError, match="symlink"):
        prepare_recipe_run(source, recipe, tmp_path / "run", "run-1")


def test_prepare_recipe_run_rejects_altered_staged_inputs(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q")
    _git(source, "config", "user.email", "test@example.com")
    _git(source, "config", "user.name", "Test")
    (source / "tracked").write_text("original")
    _git(source, "add", "tracked")
    _git(source, "commit", "-qm", "initial")
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("schemaVersion: 3\n")
    run = prepare_recipe_run(source, recipe, tmp_path / "run", "run-1")
    (run.source_dir / "tracked").write_text("tampered")
    with pytest.raises(ValueError, match="staged inputs"):
        prepare_recipe_run(source, recipe, tmp_path / "run", "run-1")
    (run.source_dir / "tracked").write_text("original")
    run.recipe.write_text("schemaVersion: 1\n")
    with pytest.raises(ValueError, match="staged inputs"):
        prepare_recipe_run(source, recipe, tmp_path / "run", "run-1")


def test_snapshot_preserves_patch_for_tracked_addition_deletion_and_mode(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q")
    _git(source, "config", "user.email", "test@example.com")
    _git(source, "config", "user.name", "Test")
    (source / "deleted").write_text("old")
    (source / "script").write_text("run")
    _git(source, "add", ".")
    _git(source, "commit", "-qm", "initial")
    (source / "deleted").unlink()
    (source / "script").chmod(0o755)
    (source / "added").write_text("new")
    _git(source, "add", "added")
    (source / "untracked").write_text("excluded")
    profile = tmp_path / "profile.yaml"
    profile.write_text("schemaVersion: 3\n")
    run = prepare_recipe_run(source, profile, tmp_path / "run", "recipe-test")
    assert _git(run.source_dir, "diff", "HEAD", "--binary") == _git(
        source, "diff", "HEAD", "--binary"
    )
    assert not (run.source_dir / "untracked").exists()


def test_measurement_archive_leaves_recipe_capture_directory_available(tmp_path):
    from nanolab.comparison.experiment_02_campaign import archive_experiment_02_inputs

    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q")
    _git(source, "config", "user.email", "test@example.com")
    _git(source, "config", "user.name", "Test")
    (source / "tracked").write_text("source")
    _git(source, "add", ".")
    _git(source, "commit", "-qm", "initial")
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("schemaVersion: 3\n")
    script = tmp_path / "generator.js"
    script.write_text("// exact generator\n")
    root = tmp_path / "run"
    archive_experiment_02_inputs(root, payload=b"{}\n", script=script)

    run = prepare_recipe_run(source, recipe, root / "inputs", "pilot")

    assert run.source_dir.is_dir()
    assert prepare_recipe_run(source, recipe, root / "inputs", "pilot") == run
    archive_experiment_02_inputs(root, payload=b"{}\n", script=script)


def test_prepare_recipe_run_refuses_a_run_directory_in_the_checkout(
    tmp_path: Path,
) -> None:
    """Its outputs would land in the checkout, which nanolab only reads."""
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q")
    _git(source, "config", "user.email", "test@example.com")
    _git(source, "config", "user.name", "Test")
    (source / "tracked").write_text("one")
    _git(source, "add", ".")
    _git(source, "commit", "-qm", "initial")
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("schemaVersion: 3\n")

    with pytest.raises(ValueError, match="outside the NanoFaaS checkout"):
        prepare_recipe_run(source, recipe, source / "runs/recipe", "run-1")

    assert not (source / "runs").exists()


def _committed(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q")
    _git(source, "config", "user.email", "test@example.com")
    _git(source, "config", "user.name", "Test")
    (source / "tracked").write_text("one")
    _git(source, "add", ".")
    _git(source, "commit", "-qm", "initial")
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("schemaVersion: 3\n")
    return source, recipe


def test_a_staged_tree_moved_past_its_receipt_is_not_reused(tmp_path: Path) -> None:
    """Reproduced: an extra commit in the stage kept every tracked file equal."""
    source, recipe = _committed(tmp_path)
    run = prepare_recipe_run(source, recipe, tmp_path / "run", "run-1")
    (run.source_dir / "extra").write_text("not in the source")
    _git(run.source_dir, "add", "extra")
    _git(
        run.source_dir,
        "-c",
        "user.email=t@example.com",
        "-c",
        "user.name=T",
        "commit",
        "-qm",
        "extra",
    )

    with pytest.raises(ValueError, match="differs from its receipt"):
        prepare_recipe_run(source, recipe, tmp_path / "run", "run-1")


def test_an_untracked_input_in_the_stage_is_not_reused(tmp_path: Path) -> None:
    source, recipe = _committed(tmp_path)
    run = prepare_recipe_run(source, recipe, tmp_path / "run", "run-1")
    (run.source_dir / "extra").write_text("not in the source")

    with pytest.raises(ValueError, match="differs from its receipt"):
        prepare_recipe_run(source, recipe, tmp_path / "run", "run-1")


def test_a_killed_preparation_does_not_block_its_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reproduced: a kill before the receipt left a run directory no retry took."""
    import nanolab.workspace.recipe as recipe_module

    source, recipe = _committed(tmp_path)
    clone = recipe_module.clone_with_edits

    def killed(*args: object) -> None:
        clone(*args)  # type: ignore[arg-type]
        raise KeyboardInterrupt

    monkeypatch.setattr(recipe_module, "clone_with_edits", killed)
    # A kill runs no cleanup at all.
    monkeypatch.setattr(recipe_module.shutil, "rmtree", lambda *_a, **_k: None)
    with pytest.raises(KeyboardInterrupt):
        prepare_recipe_run(source, recipe, tmp_path / "run", "run-1")
    monkeypatch.undo()

    run = prepare_recipe_run(source, recipe, tmp_path / "run", "run-1")
    assert (run.source_dir / "tracked").read_text() == "one"


@pytest.mark.parametrize("version", [1, 2])
def test_retry_rejects_legacy_recipe_even_with_matching_receipt(
    tmp_path: Path, version: int
) -> None:
    source, recipe = _committed(tmp_path)
    directory = tmp_path / "run"
    run = prepare_recipe_run(source, recipe, directory, "run-1")
    legacy = f"schemaVersion: {version}\n".encode()
    recipe.write_bytes(legacy)
    run.recipe.write_bytes(legacy)
    metadata = directory / "recipe-inputs.json"
    receipt = json.loads(metadata.read_text())
    receipt["recipeSha256"] = hashlib.sha256(legacy).hexdigest()
    metadata.write_text(json.dumps(receipt))

    with pytest.raises(ValueError, match="schemaVersion 3"):
        prepare_recipe_run(source, recipe, directory, "run-1")
