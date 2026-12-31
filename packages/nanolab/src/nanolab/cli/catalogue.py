"""Read scenario/environment configuration and describe the public catalogue."""

from pathlib import Path

import typer
import yaml

from nanolab.application.run_options import supported_providers
from nanolab.workspace.paths import resolve_input_path


def scenario_input(value: Path) -> Path:
    """Resolve a CLI scenario path or preset name with a parameter diagnostic."""
    return _input(value, "scenarios")


def environment_input(value: Path | None) -> Path | None:
    """Resolve an optional CLI environment path or preset name."""
    return _input(value, "environments") if value is not None else None


def _input(value: Path, directory: str) -> Path:
    try:
        return resolve_input_path(value, directory)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from None


def workflow_catalog(
    scenarios_dir: Path,
) -> dict[str, tuple[tuple[str, tuple[str, ...]], ...]]:
    """Map each entry point to its scenarios and the providers each runs on.

    Per scenario, from the rule `plan` and `run` enforce: a union per workflow
    advertised every provider for a container loadtest. A scenario whose only
    entry point is `compare` is listed under it.
    """
    catalog: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
    for path in sorted(scenarios_dir.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("workflow"), str):
            continue
        backend = data.get("backend")
        providers = supported_providers(
            data["workflow"],
            backend if isinstance(backend, str) else None,
            recipe="recipeProfile" in data,
        )
        if data.get("rustComparison"):
            catalog.setdefault("compare", []).append((path.name, ("azure",)))
            continue
        entry = "compare" if "experiment01" in data else data["workflow"]
        catalog.setdefault(entry, []).append((path.name, providers))
    return {entry: tuple(rows) for entry, rows in sorted(catalog.items())}
