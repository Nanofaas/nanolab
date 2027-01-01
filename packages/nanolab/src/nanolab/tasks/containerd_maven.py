"""Stage only the three locally built containerd snapshot coordinates."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from nanolab.config.environment import EnvironmentConfig
from nanolab.config.scenario import ScenarioConfig
from nanolab.tasks.recipes.profile import read_profile as _read_profile
from nanolab.tasks.recipes.workflow import require_object

type Coordinates = tuple[tuple[str, str, str], ...]
_GROUP = "io/github/nanofaas"
_ARTIFACTS = ("containerd-java", "containerd-java-cni", "libcni-java")
# Java moved its manifest; a BOM may still pin a revision with the older path.
_MANIFESTS = (
    "scripts/containerd/dependencies.env",
    "deploy/containerd-rootless/dependencies.env",
)
_MAX_STAGED_BYTES = 64 * 1024 * 1024


def requires_containerd_maven(scenario: ScenarioConfig) -> bool:
    """Only Java control planes use the staged containerd provider dependencies."""
    if scenario.backend != "containerd":
        return False
    if scenario.workflow != "validate" or scenario.recipe_profile is None:
        return True
    profile = _read_profile(scenario.recipe_profile)
    server = require_object(profile.get("controlPlane"), "containerd controlPlane")
    return require_object(server.get("build"), "containerd build").get("mode") != "rust"


def require_platform_plugin(platform: Path) -> None:
    """Stop before VM creation when the worker would ignore the staged repository."""
    version = _read_profile(platform / "bom.yaml").get("pluginVersion")
    properties = platform / "gradle.properties"
    if (
        not properties.is_file()
        or not isinstance(version, str)
        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
    ):
        raise ValueError("Missing containerd platform plugin version")
    selected = re.findall(
        r"^[ \t]*nanofaasPluginVersion[ \t]*=[ \t]*(\S+)[ \t]*$",
        properties.read_text(),
        re.MULTILINE,
    )
    if selected != [version]:
        raise ValueError("Platform plugin version differs from bom.yaml")
    if tuple(map(int, version.split("."))) <= (0, 1, 11):
        raise ValueError(f"Gradle plugin {version} lacks containerd Maven delegation")


def platform_coordinates(platform: Path) -> Coordinates:
    """Read only the three allowed Maven versions from Java at the BOM revision."""
    bom = _read_profile(platform / "bom.yaml")
    sources = require_object(bom.get("sources"), "bom.yaml sources")
    rev = require_object(sources.get("java"), "bom.yaml java").get("rev")
    if not isinstance(rev, str) or not re.fullmatch("[0-9a-f]{40}", rev):
        raise ValueError("Invalid bom.yaml sources.java.rev")
    checkout = os.getenv("NANOFAAS_JAVA_ROOT", "").strip()
    if not checkout:
        raise ValueError(
            "Set NANOFAAS_JAVA_ROOT to a repository with the Java BOM commit"
        )
    git = ["git", "--no-replace-objects", "-C", str(Path(checkout).expanduser())]
    path, older = _MANIFESTS
    try:
        if not subprocess.check_output(
            [*git, "ls-tree", "--name-only", rev, "--", path], timeout=30
        ):
            path = older
        manifest = subprocess.check_output(
            [*git, "show", f"{rev}:{path}"], text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(
            f"NANOFAAS_JAVA_ROOT lacks containerd dependencies at {rev}"
        ) from exc
    return _coordinates(manifest, rev)


def checkout_coordinates(checkout: Path) -> Coordinates:
    """Read the versions of the Java checkout that this run builds."""
    for path in _MANIFESTS:
        if (checkout / path).is_file():
            return _coordinates((checkout / path).read_text(), str(checkout))
    raise ValueError(f"{checkout} lacks containerd dependencies")


def _coordinates(manifest: str, origin: str) -> Coordinates:
    """Accept exactly one release version for each of the three artifacts."""
    selected = []
    for artifact in _ARTIFACTS:
        key = artifact.upper().replace("-", "_") + "_COORD"
        values = [
            line.split("=", 1)[1]
            for line in manifest.splitlines()
            if line.startswith(key + "=")
        ]
        prefix = f"io.github.nanofaas:{artifact}:"
        if len(values) != 1 or not re.fullmatch(
            re.escape(prefix) + r"\d+\.\d+\.\d+", values[0]
        ):
            raise ValueError(f"Invalid Java dependency {key} at {origin}")
        selected.append((_GROUP, artifact, values[0].removeprefix(prefix)))
    if selected[0][2] != selected[1][2]:
        raise ValueError("containerd-java and CNI versions differ")
    return tuple(selected)


def remote_repository_path(environment: EnvironmentConfig) -> Path:
    """Give this environment instance an isolated, owned VM repository path."""
    home = Path(environment.target("stack").remote_home)
    return home / f"nanolab-containerd-maven-{environment.containerd_maven_token}"


def repository_for_build(environment: EnvironmentConfig | None) -> Path:
    """Resolve the same repository that provisioning stages for the stack."""
    if environment is None or environment.containerd_maven_repository is None:
        raise ValueError("containerdMavenRepository is required for a containerd build")
    if environment.provider == "multipass":
        return remote_repository_path(environment)
    if environment.provider == "local":
        return environment.containerd_maven_repository
    raise ValueError("containerd build requires a local or Multipass environment")


def stage_snapshot_repository(
    source: Path, destination: Path, *, coordinates: Coordinates
) -> dict[str, Any]:
    """Copy pinned coordinates and record exactly what will cross the VM boundary."""
    source = source.resolve()
    if not source.is_dir():
        raise ValueError(f"containerd Maven repository is absent: {source}")
    if destination.exists():
        raise FileExistsError(destination)
    files: dict[str, str] = {}
    total = 0
    for group, artifact, version in coordinates:
        parent = Path(group) / artifact
        version_dir = parent / version
        required = tuple(
            version_dir / f"{artifact}-{version}.{suffix}" for suffix in ("jar", "pom")
        )
        optional = (
            version_dir / f"{artifact}-{version}.module",
            version_dir / "maven-metadata-local.xml",
            parent / "maven-metadata-local.xml",
        )
        for relative in (*required, *optional):
            input_path = source / relative
            if relative in required and not input_path.is_file():
                raise ValueError(f"missing Maven artifact: {relative}")
            if not input_path.exists():
                continue
            if input_path.resolve() != input_path or not input_path.is_file():
                raise ValueError(f"unsupported Maven artifact: {relative}")
            size = input_path.stat().st_size
            total += size
            if total > _MAX_STAGED_BYTES:
                raise ValueError("containerd Maven stage exceeds 64 MiB")
            output = destination / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(input_path, output)
            files[relative.as_posix()] = hashlib.sha256(output.read_bytes()).hexdigest()
    receipt: dict[str, Any] = {
        "schema": "nanolab-containerd-maven-v1",
        "source": str(source),
        "total_bytes": total,
        "files": dict(sorted(files.items())),
    }
    (destination / "nanolab-receipt.json").write_text(
        json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return receipt
