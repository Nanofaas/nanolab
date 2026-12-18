"""Plan the existing Java release from independent, immutable catalog snapshots."""

import hashlib
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import yaml

from nanolab.core.control_plane import control_plane_project
from nanolab.functions.catalog import list_functions
from nanolab.images.plan import (
    DEFAULT_ARCHITECTURES,
    DEFAULT_REGISTRY,
    ImageFlavor,
    ImagePlan,
    ImageTarget,
    _cell,
)
from nanolab.release.build import extract_commit_tree
from nanolab.release.model import git_state
from nanolab.release.recipe import (
    ReleaseRecipeGroup,
    _ProfileLoader,
    prepare_release_recipe_groups,
)
from nanolab.release.versioning import normalize_version, read_project_version
from nanolab.tasks.recipes.workflow import require_object


def _read(path: Path) -> dict[str, Any]:
    # Use the release loader so duplicate keys cannot override a pin.
    data = yaml.load(path.read_bytes(), Loader=_ProfileLoader)  # nosec B506
    return require_object(data, path.name)


def _version(value: object) -> tuple[int, ...]:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise ValueError(f"Expected a numeric release version, got {value!r}")
    return tuple(map(int, normalize_version(value)[0].split(".")))


def _snapshot(root: Path, pin: dict[str, Any], destination: Path) -> None:
    rev = pin.get("rev")
    if (
        set(pin) != {"git", "rev", "version"}
        or not isinstance(rev, str)
        or not re.fullmatch("[0-9a-f]{40}", rev)
        or not isinstance(pin["git"], str)
        or not pin["git"]
        or not (root / ".git").exists()
    ):
        raise ValueError(f"Expected a Git root and full BOM pin for {destination.name}")
    _version(pin["version"])
    kind = subprocess.run(
        ["git", "cat-file", "-t", rev],
        cwd=root,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if kind.returncode or kind.stdout.strip() != "commit":
        raise ValueError(f"Missing pinned commit for {destination.name}: {rev}")
    extract_commit_tree(root, rev, destination)
    if destination.name == "java":
        actual = read_project_version(destination)
    else:
        catalog = _read(destination / "catalog.yaml")
        if (
            type(catalog.get("schemaVersion")) is not int
            or catalog["schemaVersion"] != 1
        ):
            raise ValueError(f"Unsupported catalog schema for {destination.name}")
        actual = catalog.get("version")
    if actual != pin["version"]:
        raise ValueError(f"{destination.name} version differs from BOM")


def _check_plugin_pin(checkout: Path, key: str, plugin: str) -> None:
    role = checkout.name
    properties = checkout / "gradle.properties"
    content = properties.read_text() if properties.is_file() else ""
    # Accept one plain, single-line pin. Gradle also recognizes colon
    # and whitespace separators and keeps the last duplicate key.
    declarations = []
    continued = False
    for line in content.split("\n"):
        line = line.lstrip(" \t\f")
        if not continued and line.startswith(("#", "!")):
            continue
        name = re.split(r"[ \t\f=:]", line, maxsplit=1)[0]
        if "\\" in name or (continued and name == key):
            raise ValueError(f"Ambiguous {role} plugin version in gradle.properties")
        if name == key:
            declarations.append(line)
        continued = (len(line) - len(line.rstrip("\\"))) % 2 == 1
    if len(declarations) != 1 or not re.fullmatch(
        rf"{key}[ \t]*=[ \t]*{re.escape(plugin)}", declarations[0]
    ):
        raise ValueError(f"{role} plugin version differs from BOM")


def _check_sdk(functions_root: Path, pins: dict, catalog: dict, sdks: Path) -> None:
    sdk = pins["sdks"]
    match = re.fullmatch(r"\[([^,]+),([^,]+)\)", str(catalog.get("sdkRange")))
    if not match or not _version(match[1]) <= _version(sdk["version"]) < _version(
        match[2]
    ):
        raise ValueError("SDK version outside the functions catalog sdkRange")
    if not (sdks / "runtimes/watchdog/Dockerfile").is_file():
        raise ValueError("Missing SDK watchdog Dockerfile")
    result = subprocess.run(
        ["git", "ls-tree", pins["functions"]["rev"], "--", ".nanofaas/sdk"],
        cwd=functions_root,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    if result.stdout.strip() != f"160000 commit {sdk['rev']}\t.nanofaas/sdk":
        raise ValueError("Functions SDK gitlink differs from BOM")
    entries = require_object(_read(sdks / "catalog.yaml").get("entries"), "SDK entries")
    for name in ("java", "java-lite", "rust", "python", "bash", "go", "javascript"):
        relative = "runtimes/watchdog" if name == "bash" else f"sdks/{name}"
        entry = require_object(entries.get(name), name)
        if (
            entry.get("path") != relative
            or _read(sdks / relative / "sdk.yaml").get("id") != name
        ):
            raise ValueError(f"Missing SDK {name} in pinned catalog")


def _targets(work: Path, pins: dict, catalog: dict) -> tuple[ImageTarget, ...]:
    functions = work / "functions"
    project = Path("java") / control_plane_project(work / "java")
    watchdog = Path("sdks/runtimes/watchdog")
    targets = [
        ImageTarget(
            "control-plane", ("jvm", "native"), project / "Dockerfile", project
        ),
        ImageTarget("watchdog", ("default",), watchdog / "Dockerfile", watchdog),
    ]
    entries = require_object(catalog.get("entries"), "functions entries")
    service = require_object(entries.get("warm-echo"), "warm-echo")
    warm = Path("services/java/warm-echo")
    if (
        service.get("kind") != "service"
        or service.get("path") != warm.as_posix()
        or _read(functions / warm / "function.yaml").get("name") != "warm-echo"
    ):
        raise ValueError("Expected warm-echo in the services catalog")
    projects = [(functions / warm, functions / warm, "java", "warm-echo")]
    for function in list_functions(functions):
        if function.runtime == "fixture":
            continue
        if function.standalone is None or function.example_dir is None:
            raise ValueError(f"Missing standalone implementation for {function.key}")
        projects.append(
            (
                function.example_dir,
                function.standalone.context,
                function.example_dir.name,
                function.family,
            )
        )
    for directory, context, sdk, family in projects:
        manifest = _read(directory / "deploy.yaml")
        if manifest.get("sdkSource") != pins["sdks"]:
            raise ValueError(f"SDK pin differs from BOM for {family}/{sdk}")
        relative = context.relative_to(work)
        flavors: tuple[ImageFlavor, ...]
        if sdk == "java":
            flavors = ("jvm", "native")
        elif sdk == "java-lite":
            flavors = ("native",)
        else:
            flavors = ("default",)
        targets.append(
            ImageTarget(f"{sdk}-{family}", flavors, relative / "Dockerfile", relative)
        )
    for target in targets:
        if not (work / target.dockerfile).is_file():
            raise ValueError(f"Missing Dockerfile for {target.name}")
    return tuple(sorted(targets, key=lambda t: t.name))


def _group_inventory(group: ReleaseRecipeGroup, plugin: str) -> dict:
    recipe = yaml.safe_load(group.profile_bytes)

    images = {}
    blocked = []
    for cell in group.cells:
        owner, *path = cell.target.context.parts
        images[cell.target.name] = {
            "image": cell.image,
            "owner": owner,
            "context": Path(*path).as_posix(),
        }
        # Schema v3 started in 0.1.9. Container support followed in 0.1.10.
        if plugin == "0.1.9" and cell.flavor == "native" and owner == "functions":
            blocked.append(cell.target.name)
    return {
        "profileSha256": group.profile_digest,
        "tag": group.tag,
        "registry": recipe["registry"]["repository"],
        "architecture": group.cells[0].architecture,
        "recipe": recipe,
        "images": images,
        "blockedImages": blocked,
        "blockReason": "Plugin 0.1.9 requires a host builder for native Java catalogs"
        if blocked
        else None,
    }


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


def plan_catalog_release(bom: Path, java: Path, functions: Path, sdks: Path) -> dict:
    """Check all six guarded profiles without calling builders or the Azure workflow."""
    root = bom.parent.resolve()
    if bom.name != "bom.yaml" or not (root / ".git").exists():
        raise ValueError("Expected bom.yaml at the platform repository root")
    commit = git_state(root).commit
    raw = _committed_file(root, commit, "bom.yaml")
    profiles = {
        flavor: _committed_file(root, commit, f"recipes/release/{flavor}.yaml")
        for flavor in ("default", "jvm", "native")
    }
    data = require_object(yaml.load(raw, Loader=_ProfileLoader), "BOM")  # nosec B506
    if type(data.get("schemaVersion")) is not int or data["schemaVersion"] != 1:
        raise ValueError("Unsupported BOM schema")
    plugin = data.get("pluginVersion", "")
    if _version(plugin) < (0, 1, 9):
        raise ValueError("Recipe schema v3 requires plugin 0.1.9 or newer")
    sources = require_object(data.get("sources"), "BOM sources")
    roots = {"java": java, "functions": functions, "sdks": sdks}
    pins = {key: require_object(sources.get(key), key) for key in roots}
    with TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        for key, root in roots.items():
            _snapshot(root, pins[key], work / key)
        for role, key in (
            ("java", "nanofaasGradlePluginVersion"),
            ("functions", "nanofaasPluginVersion"),
        ):
            _check_plugin_pin(work / role, key, plugin)
        catalog = _read(work / "functions/catalog.yaml")
        _check_sdk(functions, pins, catalog, work / "sdks")
        targets = _targets(work, pins, catalog)
        tag = normalize_version(pins["java"]["version"])[1]
        architectures = {}
        for arch in DEFAULT_ARCHITECTURES:
            cells = tuple(
                _cell(target, arch, mode, tag, DEFAULT_REGISTRY)
                for target in targets
                for mode in target.flavors
            )
            groups = prepare_release_recipe_groups(
                work / "java",
                ImagePlan(tag, DEFAULT_REGISTRY, targets, cells),
                platform_profiles=profiles,
                architecture=arch,
            )
            architectures[arch] = {
                group.flavor: _group_inventory(group, plugin) for group in groups
            }
    return {
        "scope": "inventory",
        "platformCommit": commit,
        "pluginVersion": plugin,
        "bomSha256": hashlib.sha256(raw).hexdigest(),
        "sources": pins,
        "architectures": architectures,
    }
