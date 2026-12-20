"""The catalogue of nanoFaaS example functions and the presets over them.

Load the declared catalog entries and append NanoLab fixtures.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import yaml

from nanolab.core.deployment import LOCAL_REGISTRY
from nanolab.core.models import FunctionRuntimeKind
from nanolab.workspace.paths import nanofaas_root_from_env


def configured_functions_root() -> Path | None:
    """Opt in to a standalone catalog only in workflows that can use it."""
    configured = os.getenv("NANOFAAS_FUNCTIONS_ROOT")
    if configured is None:
        return None
    root = Path(configured).expanduser().resolve()
    if not configured.strip() or not (root / "catalog.yaml").is_file():
        raise ValueError(
            "NANOFAAS_FUNCTIONS_ROOT must point to a checkout containing catalog.yaml"
        )
    return root


@dataclass(frozen=True)
class StandaloneSource:
    """Registration and build context can differ for shared Rust handlers."""

    name: str
    context: Path


@dataclass(frozen=True)
class FunctionDefinition:
    """One example function: its catalogue key, family, runtime and default image."""

    key: str
    family: str
    runtime: FunctionRuntimeKind
    description: str
    example_dir: Path | None
    default_image: str | None
    default_payload_file: str | None
    standalone: StandaloneSource | None = None


_DISCOVERABLE_RUNTIMES: frozenset[FunctionRuntimeKind] = frozenset(
    {"java", "java-lite", "go", "rust", "python", "exec", "javascript"}
)


def _load_function_manifest(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = yaml.safe_load(raw) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Invalid function manifest: {path}")
    return data


def _catalog_metadata(
    manifest: dict[str, object],
    manifest_path: Path,
) -> dict[str, object]:
    catalog_data = manifest.get("catalog")
    if catalog_data is None:
        return {}
    if not isinstance(catalog_data, dict):
        raise ValueError(f"Invalid function catalog metadata: {manifest_path}")
    return catalog_data


def _catalog_string(
    catalog: dict[str, object],
    field: str,
    manifest_path: Path,
) -> str | None:
    value = catalog.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Invalid function catalog field {field}: {manifest_path}")
    return value


def _catalog_runtime(
    catalog: dict[str, object],
    manifest_path: Path,
) -> FunctionRuntimeKind | None:
    runtime = _catalog_string(catalog, "runtime", manifest_path)
    if runtime is None:
        return None
    if runtime not in _DISCOVERABLE_RUNTIMES:
        raise ValueError(f"Unsupported function runtime: {runtime}")
    return cast(FunctionRuntimeKind, runtime)


def _image_runtime_prefix(runtime_dir: str, runtime: FunctionRuntimeKind) -> str:
    if runtime == "exec":
        return "bash"
    if runtime == "java-lite":
        return "java-lite"
    return runtime_dir


def _default_image(runtime_dir: str, runtime: FunctionRuntimeKind, family: str) -> str:
    prefix = _image_runtime_prefix(runtime_dir, runtime)
    return f"{LOCAL_REGISTRY}/nanofaas/{prefix}-{family}:e2e"


def _record_function_key(seen: set[str], key: str) -> None:
    if key in seen:
        raise ValueError(f"Duplicate function key: {key}")
    seen.add(key)


def _read_catalog_file(path: Path) -> dict[str, object]:
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"Missing or linked catalog file: {path}")
    try:
        return _load_function_manifest(path)
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"Cannot read catalog file: {path}: {exc}") from exc


def _standalone_function(path: Path, families: dict[str, Path]) -> FunctionDefinition:
    project = path.parent
    sdk = project.name
    family = project.parent.name
    manifest = _read_catalog_file(path)
    metadata = _catalog_metadata(manifest, path)
    runtime = _catalog_runtime(metadata, path)
    name = manifest.get("name")
    if (
        runtime is None
        or metadata.get("family") != family
        or sdk != ("bash" if runtime == "exec" else runtime)
        or not isinstance(name, str)
        or not name.strip()
    ):
        raise ValueError(f"Invalid function identity in {path}")

    shared = manifest.get("buildFrom", family)
    if (
        not isinstance(shared, str)
        or shared not in families
        or (shared != family and runtime != "rust")
    ):
        raise ValueError(f"Invalid buildFrom in {path}")
    if shared != family:
        env = manifest.get("env")
        if not isinstance(env, dict) or env.get("FUNCTION_HANDLER") != family:
            raise ValueError(f"Expected FUNCTION_HANDLER={family} in {path}")
    context = families[shared] / sdk
    cli = manifest.get("x-cli")
    build = cli.get("build") if isinstance(cli, dict) else None
    declared = build.get("context") if isinstance(build, dict) else None
    dockerfile = context / "Dockerfile"
    if (
        not isinstance(build, dict)
        or build.get("dockerfile") != "Dockerfile"
        or not isinstance(declared, str)
        or not declared
        or Path(declared).is_absolute()
        or (project / declared).resolve() != context
        or dockerfile.resolve() != dockerfile
        or not dockerfile.is_file()
    ):
        raise ValueError(f"Invalid Docker build context in {path}")

    # Deployment defaults may point at published images. Local builds need
    # their own registry names, while existing local tags stay unchanged.
    image = _catalog_string(metadata, "defaultImage", path)
    if not image or not image.startswith(f"{LOCAL_REGISTRY}/"):
        image = _default_image(sdk, runtime, family)
    payload = _catalog_string(metadata, "defaultPayload", path)
    if payload is not None and (not payload or Path(payload).name != payload):
        raise ValueError(f"Invalid defaultPayload in {path}")
    return FunctionDefinition(
        key=f"{family}-{runtime}",
        family=family,
        runtime=runtime,
        description=_catalog_string(metadata, "description", path)
        or f"{family} {runtime} example function.",
        example_dir=project,
        default_image=image,
        default_payload_file=payload,
        standalone=StandaloneSource(name, context),
    )


def _standalone_functions(root: Path) -> list[FunctionDefinition]:
    index = root / "catalog.yaml"
    catalog = _read_catalog_file(index)
    entries = catalog.get("entries")
    if catalog.get("schemaVersion") != 1 or not isinstance(entries, dict):
        raise ValueError(f"Expected schemaVersion 1 and entries in {index}")
    families: dict[str, Path] = {}
    for family, entry in entries.items():
        if not isinstance(entry, dict):
            raise ValueError(f"Invalid entry {family!r} in {index}")
        if entry.get("kind") == "service":
            continue
        if (
            entry.get("kind", "function") != "function"
            or not isinstance(family, str)
            or not family
            or family.startswith((".", "-"))
            or Path(family).name != family
            or entry.get("path") != f"functions/{family}"
        ):
            raise ValueError(f"Invalid family {family!r} in {index}")
        directory = root / "functions" / family
        family_file = directory / "function.yaml"
        if (
            not family_file.is_file()
            or _read_catalog_file(family_file).get("name") != family
        ):
            raise ValueError(f"Invalid family {family_file} referenced by {index}")
        families[family] = directory
    if not families:
        raise ValueError(f"No functions declared in {index}")
    functions = []
    for directory in families.values():
        manifests = sorted(directory.glob("*/deploy.yaml"))
        if not manifests:
            raise ValueError(f"No deploy.yaml in {directory} referenced by {index}")
        functions.extend(_standalone_function(path, families) for path in manifests)
    return functions


_FIXTURE_FUNCTIONS: tuple[FunctionDefinition, ...] = (
    FunctionDefinition(
        key="tool-metrics-echo",
        family="metrics-echo",
        runtime="fixture",
        description="Deterministic fixture used by the controlplane metrics flow.",
        example_dir=None,
        default_image=None,
        default_payload_file="echo-sample.json",
    ),
)


def catalog_root(root: Path | None = None) -> Path:
    """Prefer a supplied catalog (including staged snapshots) to operator paths."""
    if root is not None and (
        (root / "catalog.yaml").exists() or (root / "catalog.yaml").is_symlink()
    ):
        return root.resolve()
    return configured_functions_root() or root or nanofaas_root_from_env()


def family_input(root: Path, family: str, name: str) -> Path:
    """Resolve performance samples and independent test oracles by family."""
    section = "payloads" if name.startswith("performance-") else "tests"
    path = catalog_root(root).resolve() / "functions" / family / section / name
    if path.resolve() != path:
        raise ValueError(f"Linked function input: {path}")
    return path


def remote_catalog_command(argv: tuple[str, ...]) -> tuple[str, ...]:
    """Rebase only catalog arguments, passing values as positional shell parameters."""
    root = configured_functions_root()
    if root is None:
        return argv
    translated = tuple(
        "./" + str(Path(arg).relative_to(root))
        if arg.startswith(str(root) + "/")
        else arg
        for arg in argv
    )
    if translated == argv:
        return argv
    return (
        "sh",
        "-ec",
        'cd "$HOME/nanolab-catalog" && exec "$@"',
        "catalog",
        *translated,
    )


def _load_functions(root: Path | None = None) -> tuple[FunctionDefinition, ...]:
    source = catalog_root(root)
    discovered = _standalone_functions(source.resolve())
    functions = (*discovered, *_FIXTURE_FUNCTIONS)
    seen: set[str] = set()
    for function in functions:
        _record_function_key(seen, function.key)
    return functions


def _function_index(root: Path | None = None) -> dict[str, FunctionDefinition]:
    return {function.key: function for function in _load_functions(root)}


def _definition_from_index(
    index: dict[str, FunctionDefinition],
    key: str,
) -> FunctionDefinition:
    try:
        return index[key]
    except KeyError as exc:
        raise ValueError(f"Unknown function: {key}") from exc


def list_functions(root: Path | None = None) -> list[FunctionDefinition]:
    """Return every known function, catalogued entries before fixture entries."""
    return list(_load_functions(root))


def resolve_function_definition(
    key: str, root: Path | None = None
) -> FunctionDefinition:
    """Return the function registered under ``key``.

    Raises ValueError when no function has that key.
    """
    require_supported_runtimes((key,))
    index = _function_index(root)
    return _definition_from_index(index, key)


def require_supported_runtimes(keys: tuple[str, ...]) -> None:
    """Reject explicitly selected unsupported runtimes before VM acquisition."""
    for key in keys:
        if any(key == fixture.key for fixture in _FIXTURE_FUNCTIONS):
            continue
        runtime = key.rsplit("-", 1)[-1]
        if runtime in _DISCOVERABLE_RUNTIMES or key.endswith("-java-lite"):
            continue
        raise ValueError(f"Unsupported function runtime: {runtime} for {key}")
