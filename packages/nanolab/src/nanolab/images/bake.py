"""Render an image plan as the JSON input Buildx Bake consumes.

Every cell becomes one Bake target, and the targets are grouped by
architecture plus one group holding all of them, so an experiment can build a
single architecture or the whole matrix without restating the plan on the
command line.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from nanolab.images.plan import ImageCell, ImageFlavor, ImagePlan


def render_bake(
    plan: ImagePlan,
    *,
    selectors: Sequence[str] = (),
    flavors: Sequence[ImageFlavor] = ("jvm", "native", "default"),
) -> dict[str, Any]:
    """Render selected Dockerfile cells using Buildx Bake's JSON input schema."""
    requested = frozenset(selectors)
    known = plan.target_names
    unknown = sorted(requested - known)
    if unknown:
        raise ValueError(f"unknown image target: {', '.join(unknown)}")
    selected_flavors = frozenset(flavors)
    cells = tuple(
        cell
        for cell in plan.cells
        if (not requested or cell.target.name in requested)
        and cell.flavor in selected_flavors
    )
    if requested and not cells:
        raise ValueError(f"selector has no Bake cells: {', '.join(sorted(requested))}")

    names_by_architecture = {
        architecture: [
            _bake_name(cell) for cell in cells if cell.architecture == architecture
        ]
        for architecture in ("amd64", "arm64")
    }
    all_names = names_by_architecture["amd64"] + names_by_architecture["arm64"]
    return {
        "group": {
            "default": {"targets": all_names},
            "docker-amd64": {"targets": names_by_architecture["amd64"]},
            "docker-arm64": {"targets": names_by_architecture["arm64"]},
            "docker-all": {"targets": all_names},
        },
        "target": {_bake_name(cell): _bake_target(cell) for cell in cells},
    }


def render_bake_json(
    plan: ImagePlan,
    *,
    selectors: Sequence[str] = (),
    flavors: Sequence[ImageFlavor] = ("jvm", "native", "default"),
) -> str:
    """Return the Bake file serialized as indented JSON with a trailing newline."""
    return (
        json.dumps(
            render_bake(plan, selectors=selectors, flavors=flavors),
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )


def _bake_name(cell: ImageCell) -> str:
    return f"{cell.target.name}-{cell.architecture}-{cell.flavor}"


def _bake_target(cell: ImageCell) -> dict[str, list[str] | str | dict[str, str]]:
    dockerfile = cell.dockerfile
    if cell.context != Path() and dockerfile.is_relative_to(cell.context):
        dockerfile = dockerfile.relative_to(cell.context)
    target: dict[str, list[str] | str | dict[str, str]] = {
        "context": cell.context.as_posix(),
        "dockerfile": dockerfile.as_posix(),
        "platforms": [cell.platform],
        "tags": [cell.image],
    }
    if cell.native_build and cell.target.catalog_project:
        target.pop("dockerfile")
        # Bake parses both interpolation and directive markers in inline Dockerfiles.
        content = dockerfile.read_text(encoding="utf-8")
        target["dockerfile-inline"] = content.replace("${", "$${").replace("%{", "%%{")
    args = cell.build_args
    if cell.native_build and cell.target.catalog_project:
        args["COMPONENT"] = cell.target.catalog_project.name
    if args:
        target["args"] = args
    return target
