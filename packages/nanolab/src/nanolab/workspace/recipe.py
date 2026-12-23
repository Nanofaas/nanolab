"""Create a writable, reproducible NanoFaaS source for one recipe run."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml

from nanolab.workspace.git import git_output


@dataclass(frozen=True, slots=True)
class RecipeRun:
    """Paths and tag for an isolated recipe build."""

    source_dir: Path
    recipe: Path
    output_dir: Path
    tag: str


def verify_staged_inputs(source: Path, staged: Path) -> None:
    """Check every tracked source path, including additions absent from HEAD."""
    for raw_name in git_output(source, "ls-files", "-z").split(b"\0"):
        if not raw_name:
            continue
        name = os.fsdecode(raw_name)
        original = source / name
        copy = staged / name
        for root, path in ((source, original), (staged, copy)):
            if path.is_symlink() and not path.resolve().is_relative_to(root):
                raise ValueError(f"Recipe source symlink escapes checkout: {name}")
        if original.is_symlink():
            same = copy.is_symlink() and original.readlink() == copy.readlink()
        elif original.is_file():
            same = (
                copy.is_file()
                and not copy.is_symlink()
                and original.read_bytes() == copy.read_bytes()
                and bool(original.stat().st_mode & 0o111)
                == bool(copy.stat().st_mode & 0o111)
            )
        else:
            same = not copy.exists() and not copy.is_symlink()
        if not same:
            raise ValueError(f"Recipe staged inputs differ from source: {name}")


def tracked_state(source: Path) -> tuple[str, bytes]:
    """Return the checkout's HEAD and the binary diff of its tracked edits."""
    revision = git_output(source, "rev-parse", "HEAD").decode().strip()
    return revision, git_output(source, "diff", "HEAD", "--binary", "--no-ext-diff")


def clone_with_edits(
    source: Path, destination: Path, revision: str, patch: bytes
) -> None:
    """Clone `revision` of `source` into `destination` and apply `patch` to it.

    Untracked files are not copied. The source is only read, and must still be
    at `revision` with the same edits once the copy is verified.
    """
    subprocess.run(
        (
            "git",
            "clone",
            "--no-hardlinks",
            "--no-checkout",
            "-q",
            str(source),
            str(destination),
        ),
        check=True,
        capture_output=True,
        timeout=600,
    )
    git_output(destination, "checkout", "-q", "--detach", revision)
    if patch:
        subprocess.run(
            ("git", "apply", "--index", "--binary", "-"),
            cwd=destination,
            input=patch,
            check=True,
            capture_output=True,
            timeout=600,
        )
    verify_stage(source, destination, revision)
    if tracked_state(source) != (revision, patch):
        raise RuntimeError("NanoFaaS source changed while it was being staged")


def verify_stage(source: Path, staged: Path, revision: str) -> None:
    """Check that a stage holds exactly the inputs its receipt names.

    Equal tracked files are not enough: a commit or an untracked file added
    in the stage changes what a build sees while every file of the source
    still compares equal, so its HEAD and its inventory count too.
    """
    verify_staged_inputs(source, staged)
    head = git_output(staged, "rev-parse", "HEAD").decode().strip()
    untracked = git_output(staged, "ls-files", "--others", "--exclude-standard")
    if head != revision or untracked:
        raise ValueError(f"Recipe staged source differs from its receipt: {staged}")


def staged_source_identity(run: RecipeRun) -> dict[str, object]:
    """Return the source a recipe report built from `run` must name."""
    identity = json.loads((run.source_dir.parent / "recipe-inputs.json").read_bytes())
    return {
        "revision": identity["revision"],
        "dirty": identity["patchSha256"] != hashlib.sha256(b"").hexdigest(),
    }


def require_recipe_v3(profile: object) -> None:
    """Check the input or report identity independently of the distribution format."""
    version = profile.get("schemaVersion") if isinstance(profile, dict) else None
    if type(version) is not int or version != 3:
        raise ValueError("Expected Gradle recipe schemaVersion 3")


def prepare_recipe_run(
    source: Path, recipe: Path, run_dir: Path, tag: str
) -> RecipeRun:
    """Clone tracked source and overlay its tracked edits without touching it."""
    source = source.resolve()
    recipe = recipe.resolve()
    run_dir = run_dir.resolve()
    if run_dir.is_relative_to(source):
        raise ValueError(
            "the recipe run directory must be outside the NanoFaaS checkout"
        )
    revision, patch = tracked_state(source)
    profile = recipe.read_bytes()
    identity = {
        "source": str(source),
        "revision": revision,
        "patchSha256": hashlib.sha256(patch).hexdigest(),
        "recipeSha256": hashlib.sha256(profile).hexdigest(),
        "tag": tag,
    }
    metadata = run_dir / "recipe-inputs.json"
    result = RecipeRun(
        run_dir / "source", run_dir / "recipe.yaml", run_dir / "distribution", tag
    )
    reuse = run_dir.exists()
    if reuse:
        if not metadata.is_file() or json.loads(metadata.read_text()) != identity:
            raise ValueError(f"Recipe run directory has different inputs: {run_dir}")
        if result.recipe.read_bytes() != profile:
            raise ValueError("Recipe staged inputs differ from source: recipe.yaml")
    require_recipe_v3(yaml.safe_load(profile))
    if reuse:
        verify_stage(source, result.source_dir, revision)
        return result
    # Prepared beside the run directory and renamed into place only once whole,
    # so a killed preparation leaves nothing a retry would take for a stage.
    # ponytail: a kill leaves a hidden .<run>.* directory behind; harmless,
    # sweep them only if they start to add up.
    run_dir.parent.mkdir(parents=True, exist_ok=True)
    partial = Path(tempfile.mkdtemp(prefix=f".{run_dir.name}.", dir=run_dir.parent))
    try:
        clone_with_edits(source, partial / "source", revision, patch)
        (partial / "recipe.yaml").write_bytes(profile)
        (partial / "recipe-inputs.json").write_text(
            json.dumps(identity, indent=2) + "\n"
        )
        partial.rename(run_dir)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return result


def stage_catalog(
    root: Path, destination: Path, *, revision: str | None = None
) -> Path:
    """Materialize the clean catalog and its pinned SDK in an owned checkout."""
    if destination.resolve().is_relative_to(root.resolve()):
        raise ValueError("Contract outputs must be outside the catalog")
    if git_output(root, "status", "--porcelain"):
        raise ValueError("Contract qualification requires a clean functions catalog")
    head = git_output(root, "rev-parse", "HEAD").decode().strip()
    if revision is not None and head != revision:
        raise ValueError("Functions catalog revision changed before staging")
    revision = head
    sdk = Path(".nanofaas/sdk")
    pin = git_output(root, "rev-parse", f"{revision}:{sdk}").decode().strip()
    sdk_root = root / sdk
    origin = "https://github.com/Nanofaas/nanofaas-sdks"
    if (
        not (sdk_root / ".git").exists()
        or git_output(sdk_root, "config", "--get", "remote.origin.url")
        .decode()
        .strip()
        .removesuffix(".git")
        != origin
    ):
        raise ValueError("Initialize the catalog SDK submodule from its public origin")
    destination.mkdir(parents=True, exist_ok=False)
    stage = destination / "source"
    git_output(root, "clone", "--no-hardlinks", "--no-checkout", str(root), str(stage))
    git_output(stage, "checkout", "--detach", revision)
    git_output(
        stage, "clone", "--no-hardlinks", "--no-checkout", str(sdk_root), str(sdk)
    )
    git_output(stage / sdk, "remote", "set-url", "origin", origin)
    git_output(stage / sdk, "checkout", "--detach", pin)
    if git_output(stage, "status", "--porcelain"):
        raise ValueError("Contract source differs from the selected commit")
    return stage
