"""Verify the explicit local CLI profile before constructing a Sonata graph."""

from __future__ import annotations

import hashlib
import json
import platform
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import yaml
from sonata_engine import Resource, TaskInputs

from nanolab.tasks.recipes.workflow import (
    RecipeDistribution,
    RecipeImage,
    read_distribution,
)
from nanolab.tasks.resource_tasks import resource_of

type LocalDistribution = RecipeDistribution[RecipeImage | None]
MODULES = {"runtime-config", "container-deployment-provider"}


def profile_revision(root: Path) -> str:
    """Read an independent platform identity from a trusted metadata export."""
    marker = root / "platform-revision"
    if (root / ".git").exists() or marker.is_symlink() or not marker.is_file():
        raise ValueError(
            "Expected a profile export with platform-revision, outside Git"
        )
    revision = marker.read_text().strip()
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("Expected a full platform revision")
    return revision


def host_target() -> str:
    """Return the native target of a locally executed distribution."""
    machine = {"arm64": "aarch64", "amd64": "x86_64"}.get(
        platform.machine(), platform.machine()
    )
    suffix = {"Darwin": "apple-darwin", "Linux": "unknown-linux-gnu"}.get(
        platform.system()
    )
    if not suffix or machine not in {"aarch64", "x86_64"}:
        raise ValueError("Unsupported local distribution target")
    return f"{machine}-{suffix}"


def _check_path(root: Path, relative: str) -> Path:
    path = root / relative
    if (
        not relative
        or Path(relative).is_absolute()
        or ".." in Path(relative).parts
        or path.resolve() != path
        or not path.is_file()
    ):
        raise ValueError(f"Unsafe or missing distribution file: {relative}")
    return path


def cli_zip_members(path: Path) -> dict[str, str]:
    """Only materialize the Gradle launcher and its Java libraries."""
    entries = {}
    try:
        with ZipFile(path) as archive:
            for info in archive.infolist():
                parts = Path(info.filename).parts
                if (
                    ".." in parts
                    or info.filename.startswith("/")
                    or "\\" in info.filename
                    or (info.external_attr >> 16) & 0o170000 == 0o120000
                ):
                    raise ValueError("Unsafe CLI archive entry")
                if info.is_dir():
                    continue
                if len(parts) != 3 or parts[0] != path.stem:
                    raise ValueError("Invalid CLI archive layout")
                relative = "/".join(parts[1:])
                if relative in entries:
                    raise ValueError("Duplicate CLI archive entry")
                if relative == "bin/nanofaas-cli" or (
                    parts[1] == "lib" and relative.endswith(".jar")
                ):
                    entries[relative] = info.filename
    except BadZipFile as error:
        raise ValueError("Invalid CLI archive") from error
    if "bin/nanofaas-cli" not in entries or not any(
        name.startswith("lib/") for name in entries
    ):
        raise ValueError("Incomplete CLI distribution")
    return entries


def verify_files(dist: LocalDistribution, *, target: str) -> None:
    """Verify all files and native targets, including a replaced CLI."""
    root = dist.report.resolve().parent
    seen = set()
    for component in dist.components:
        paths = {}
        for record in component.files:
            path = _check_path(root, record.path)
            if path in seen:
                raise ValueError("Duplicate distribution file")
            seen.add(path)
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != record.sha256:
                    raise ValueError(f"Invalid checksum: {record.path}")
            paths[record.path] = record.sha256
        if component.kind == "function":
            if component.image is None or not re.fullmatch(
                "sha256:[0-9a-f]{64}", component.image.id
            ):
                raise ValueError("Function must have an immutable image ID")
            continue
        if component.sdk == "rust":
            rust = component.rust or {}
            binary = (
                "cli/nanofaas"
                if component.kind == "cli"
                else "control-plane/nanofaas-control-plane"
            )
            if (
                rust.get("target") != target
                or binary not in paths
                or rust.get("binarySha256") != paths[binary]
                or rust.get("sourceCommit") != (component.source or {}).get("revision")
            ):
                raise ValueError("Rust target, source or binary identity mismatch")
            manifest_path = f"{component.kind}/artifact-manifest.json"
            if rust.get("manifest") != manifest_path or manifest_path not in paths:
                raise ValueError("Missing or unexpected Rust manifest")
            manifest = json.loads((root / manifest_path).read_text())
            field = "modules" if component.kind == "cli" else "effectiveModules"
            if (
                not isinstance(manifest, dict)
                or manifest.get("schemaVersion") != 1
                or any(
                    manifest.get(k) != rust[k]
                    for k in ("target", "binarySha256", "sourceCommit")
                )
                or sorted(manifest.get(field, [])) != sorted(dist.modules)
            ):
                raise ValueError("Rust manifest differs from the distribution")
        elif component.kind == "cli":
            if (
                component.artifact not in paths
                or not component.artifact
                or not component.artifact.endswith(".zip")
            ):
                raise ValueError("Missing CLI zip")
            cli_zip_members(root / component.artifact)
        elif "control-plane/app.jar" not in paths:
            raise ValueError("Missing control-plane app.jar")


def load_profile(
    root: Path, report: Path, role: str, *, target: str
) -> LocalDistribution:
    """Bind the report to a known recipe and to the platform's independent BOM."""
    if role not in {"java", "rust"}:
        raise ValueError("Unknown CLI profile")
    recipe = root / "recipes" / f"cli-contract-{role}.yaml"
    dist = read_distribution(
        report.resolve(), recipe=recipe, tag="local", published=False, allow_files=True
    )
    if (
        set(dist.modules) != MODULES
        or dist.control_plane().sdk != role
        or sorted((c.kind, c.name, c.sdk) for c in dist.components)
        != [
            ("cli", "nanofaas-cli", role),
            ("control-plane", "control-plane", role),
            ("function", "word-stats", "java"),
        ]
    ):
        raise ValueError("Unsupported CLI profile modules or server")
    if dist.source is None or dist.source.get("dirty") is not False:
        raise ValueError("Expected a clean platform source")
    pins = yaml.safe_load((root / "bom.yaml").read_text())["sources"]

    def check(source, key):
        pin = pins[key]
        if (
            not source
            or source.get("revision") != pin["rev"]
            or source.get("dirty") is not False
            or source.get("origin") != pin["git"]
            or source.get("version") != pin["version"]
        ):
            raise ValueError(f"Unexpected {key} source")

    for component in dist.components:
        if component.kind == "function":
            check(component.source, "functions")
            check(component.sdk_source, "sdks")
        else:
            check(component.source, role)
    verify_files(dist, target=target)
    return dist


@dataclass(frozen=True)
class DistributionInputs:
    """The host binary and function come from the primary profile."""

    primary: LocalDistribution
    client: LocalDistribution
    target: str
    image: str
    cli_sha: str

    @property
    def java_cli(self) -> bool:
        """Return whether the selected CLI uses the JVM launcher."""
        return self.client.control_plane().sdk == "java"


def select_inputs(
    root: Path, report: Path, reference: Path | None, *, target: str
) -> DistributionInputs:
    """Allow only the two CLI recipes and an optional Java reference."""
    try:
        name = json.loads(report.read_text())["recipe"]["name"]
        if name not in ("cli-contract-java", "cli-contract-rust"):
            raise ValueError("Unexpected CLI recipe")
        primary = load_profile(
            root, report, name.removeprefix("cli-contract-"), target=target
        )
        client = (
            load_profile(root, reference, "java", target=target)
            if reference
            else primary
        )
    except (OSError, KeyError, TypeError, yaml.YAMLError) as error:
        raise ValueError(f"Invalid distribution inputs: {error}") from error
    if primary.source != client.source or set(primary.modules) != set(client.modules):
        raise ValueError("Different platform revisions or modules")
    image = primary.function("word-stats", "java").image
    other = client.function("word-stats", "java").image
    if not image or not other or image.id != other.id:
        raise ValueError("Function image differs from the Java reference")
    (cli,) = (c for c in client.components if c.kind == "cli")
    binary = cli.artifact if cli.sdk == "java" else "cli/nanofaas"
    (digest,) = (f.sha256 for f in cli.files if f.path == binary)
    return DistributionInputs(primary, client, target, image.id, digest)


def _inspect(image: str) -> str:
    return subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image],
        text=True,
        timeout=15,
    ).strip()


def stage_inputs(
    selected: DistributionInputs,
    work: Path,
    *,
    inspect_image: Callable[[str], str] = _inspect,
) -> Resource[Path]:
    """Freeze caller-owned bits privately before launching either process."""

    def acquire(_inputs: TaskInputs) -> Path:
        for dist in (selected.primary, selected.client):
            verify_files(dist, target=selected.target)
        if inspect_image(selected.image) != selected.image:
            raise ValueError("Local image differs from the selected function")
        work.mkdir(parents=True, mode=0o700, exist_ok=False)
        try:
            for dist, kind in (
                (selected.primary, "control-plane"),
                (selected.client, "cli"),
            ):
                (component,) = (c for c in dist.components if c.kind == kind)
                for record in component.files:
                    source = _check_path(dist.report.parent, record.path)
                    dest = work / record.path
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with source.open("rb") as src, dest.open("xb") as output:
                        shutil.copyfileobj(src, output)
                    with dest.open("rb") as contents:
                        if (
                            hashlib.file_digest(contents, "sha256").hexdigest()
                            != record.sha256
                        ):
                            raise ValueError("Staged artifact checksum mismatch")
                    if (
                        kind == "cli"
                        and component.sdk == "java"
                        and record.path == component.artifact
                    ):
                        members = cli_zip_members(dest)
                        with ZipFile(dest) as archive:
                            for relative, member in members.items():
                                path = work / "cli" / relative
                                path.parent.mkdir(parents=True, exist_ok=True)
                                with (
                                    archive.open(member) as content,
                                    path.open("xb") as stream,
                                ):
                                    shutil.copyfileobj(content, stream)
            cli = "cli/bin/nanofaas-cli" if selected.java_cli else "cli/nanofaas"
            (work / cli).chmod(0o700)
            if selected.primary.control_plane().sdk == "rust":
                (work / "control-plane/nanofaas-control-plane").chmod(0o700)
            return work
        except BaseException:
            shutil.rmtree(work)
            raise

    return resource_of(
        "Acquire verified CLI distribution",
        acquire,
        lambda _inputs, path: shutil.rmtree(path),
        always_release=True,
    )
