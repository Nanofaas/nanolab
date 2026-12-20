"""One platform profile, either supplied by a worker or explicitly built once."""

import re
import subprocess
from pathlib import Path
from typing import Any

import yaml

from nanolab.release.catalog_assembly import (
    _verify_images,
    _verify_report,
    run_profile_task,
)
from nanolab.release.model import digest_path, git_state
from nanolab.tasks.distribution import profile_revision
from nanolab.tasks.recipes.workflow import require_object, require_string


class _ProfileLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(key, deep=deep) for key, _ in node.value]
        if len(keys) != len(set(keys)):
            raise ValueError("Duplicate release recipe YAML key")
        return super().construct_mapping(node, deep=deep)


def _read(path: Path) -> dict[str, Any]:
    # Use the release loader so duplicate keys cannot override a pin.
    data = yaml.load(path.read_bytes(), Loader=_ProfileLoader)  # nosec B506
    return require_object(data, path.name)


def _committed_file(root: Path, commit: str, relative: str) -> bytes:
    path = root / relative
    raw = subprocess.run(
        ["git", "show", f"{commit}:{relative}"],
        cwd=root,
        check=True,
        capture_output=True,
        timeout=30,
    ).stdout
    if path.resolve() != path or path.read_bytes() != raw:
        raise ValueError(f"Expected unchanged platform input {relative} at {commit}")
    return raw


def consume_profile(
    root: Path,
    profile: Path,
    architecture: str,
    tag: str,
    *,
    distribution: Path | None,
    run: bool,
    validate: bool = False,
    build: bool = False,
    output: Path | None = None,
) -> dict:
    """Check a local distribution. Planning never starts Docker or builds images."""
    if architecture not in ("amd64", "arm64") or not re.fullmatch(
        r"[\w][\w.-]{0,127}", tag, re.ASCII
    ):
        raise ValueError("Expected amd64 or arm64 and a valid image tag")
    if distribution is not None and (validate or build or output):
        raise ValueError("--distribution cannot request Gradle or an output directory")
    if run and distribution is None and not build:
        raise ValueError("Supply --distribution or request --build with --output")
    if build != (output is not None):
        raise ValueError("--build requires a new --output directory")

    root = root.resolve()
    recipe = root / profile
    bom = root / "bom.yaml"
    if profile.is_absolute() or recipe.resolve() != recipe or bom.resolve() != bom:
        raise ValueError("Choose a relative profile inside --profile-root")
    if (root / ".git").exists():
        state = git_state(root)
        if not state.clean:
            raise ValueError("Expected a clean platform checkout")
        revision = state.commit
        for path in (recipe, bom):
            _committed_file(root, revision, path.relative_to(root).as_posix())
    else:
        if build or validate:
            raise ValueError(
                "Gradle requires a clean platform checkout for --profile-root"
            )
        revision = profile_revision(root)
    recipe_hash, bom_hash = digest_path(recipe), digest_path(bom)
    spec = _read(recipe)
    if (
        type(spec.get("schemaVersion")) is not int
        or spec["schemaVersion"] != 3
        or "cli" in spec
    ):
        raise ValueError("Expected a v3 release profile")
    registry = require_string(
        require_object(spec.get("registry"), "registry").get("repository"),
        "registry.repository",
    )
    group = {
        "architecture": architecture,
        "registry": registry,
        "tag": tag,
        "recipe": spec,
    }
    result: dict[str, object] = {
        "platformCommit": revision,
        "recipeSha256": recipe_hash,
        "bomSha256": bom_hash,
        "profile": require_string(spec.get("name"), "profile name"),
        "architecture": architecture,
        "registry": registry,
        "tag": tag,
    }

    if build or validate:
        distribution = run_profile_task(root, revision, profile, group, output)

    if distribution is not None:
        report = distribution.absolute()
        if not report.is_file() or report.is_symlink():
            raise ValueError(
                "Missing distribution.json. Supply the output from assembleRecipe."
            )
        report_hash = digest_path(report)
        pins = require_object(_read(bom).get("sources"), "source pins")
        ids = _verify_report(report, recipe, group, pins, revision)
        if run:
            _verify_images(ids, architecture)
        if report_hash != digest_path(report):
            raise ValueError("Distribution changed during verification")
        result.update(
            distribution=str(report), distributionSha256=report_hash, images=ids
        )
    if recipe_hash != digest_path(recipe) or bom_hash != digest_path(bom):
        raise ValueError("Platform profile changed during verification")
    return result
