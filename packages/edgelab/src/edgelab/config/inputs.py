"""Scenario and environment files, read into their models."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

from nanolab.api import operator_workspace_root, read_mapping

from edgelab.config.environment import OneShotEnvironment
from edgelab.config.scenario import OneShotScenario


def presets_root() -> Path:
    """Return the presets distributed with the package."""
    return Path(str(files("edgelab").joinpath("assets/presets")))


def workbench_collections_path() -> Path:
    """Where the pinned nanofaas.workbench collection is installed."""
    return operator_workspace_root() / ".ansible" / "collections"


def resolve_input_path(path: Path, directory: str) -> Path:
    """Resolve an explicit input, or a preset of the workspace or of the package."""
    path = path.expanduser()
    candidates = [path]
    if not path.is_absolute() and len(path.parts) == 1:
        candidates += [
            root / directory / path
            for root in (operator_workspace_root(), presets_root())
        ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise ValueError(f"configuration file does not exist: {path}")


def load_scenario(path: Path) -> OneShotScenario:
    """Load a scenario, resolving the files it names beside it."""
    path = resolve_input_path(path, "scenarios")
    data = read_mapping(path)
    beside = path.parent
    if "recipeProfile" in data:
        data["recipeProfile"] = (beside / str(data["recipeProfile"])).resolve()
    config = OneShotScenario.model_validate(data)
    settings = config.one_shot
    assert settings is not None  # nosec B101 - required by the model
    for artifact in (
        settings.profile,
        settings.qualification,
        settings.runtime_distribution,
        *(settings.runtime_distributions or {}).values(),
        settings.observability.vm_resource_overhead,
        settings.experiment and settings.experiment.campaign_protocol,
    ):
        if artifact is not None:
            artifact.path = (beside / artifact.path).resolve()
    return config


def load_environment(path: Path | None) -> OneShotEnvironment:
    """Load an environment by preset name or path; none means local."""
    if path is None:
        return OneShotEnvironment(provider="local")
    return OneShotEnvironment.model_validate(
        read_mapping(resolve_input_path(path, "environments"))
    )
