"""Build one BOM-pinned Java release group on the local Docker engine."""

import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from nanolab.images.plan import DEFAULT_ARCHITECTURES
from nanolab.release.catalog_plan import (
    _check_plugin_pin,
    _version,
    plan_catalog_release,
)
from nanolab.release.model import digest_path, git_state
from nanolab.release.recipe import _report_metadata
from nanolab.tasks.distribution import _check_path
from nanolab.tasks.recipes.multiarch import sha256_digest, unique_json_object
from nanolab.tasks.recipes.workflow import (
    read_distribution,
    recipe_command,
    require_object,
)


def _checkout(repo: Path, commit: str, dest: Path) -> None:
    """Stage only committed files, excluding even ignored build products."""
    subprocess.run(
        [
            "git",
            "clone",
            "--quiet",
            "--no-checkout",
            "--no-hardlinks",
            "--",
            str(repo),
            str(dest),
        ],
        check=True,
        timeout=300,
    )
    subprocess.run(
        ["git", "checkout", "--quiet", "--detach", commit],
        cwd=dest,
        check=True,
        timeout=120,
    )
    state = git_state(dest)
    if state.commit != commit or not state.clean:
        raise ValueError(f"Unexpected checkout for {dest.name}")


def _docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args],
        text=True,
        stdout=subprocess.PIPE,
        stderr=sys.stderr,
        check=True,
        timeout=60,
    ).stdout.strip()


def _gradle(root: Path, argv: tuple[str, ...], env: dict[str, str]) -> None:
    subprocess.run(argv, cwd=root, env=env, stdout=sys.stderr, check=True)


def _preflight(arch: str, refs: set[str]) -> None:
    aliases = {"amd64": {"amd64", "x86_64"}, "arm64": {"arm64", "aarch64"}}[arch]
    if platform.machine().lower() not in aliases or _docker(
        "info", "--format", "{{.OSType}}|{{.Architecture}}"
    ) not in {f"linux|{a}" for a in aliases}:
        raise ValueError(f"Expected a native {arch} host and Linux Docker engine")
    existing = _docker("image", "ls", "--format", "{{.Repository}}:{{.Tag}}")
    if occupied := refs.intersection(existing.splitlines()):
        raise ValueError(f"Refusing to overwrite local image {min(occupied)}")


def _pin(source: object, pin: object, role: str) -> None:
    pin = require_object(pin, f"{role} source pin")
    if not all(pin.get(key) for key in ("rev", "git", "version")):
        raise ValueError(f"Incomplete source pin for {role}")
    record = require_object(source, f"{role} source")
    if (
        record.get("revision") != pin["rev"]
        or record.get("origin") != pin["git"]
        or record.get("version") != pin["version"]
        or record.get("dirty") is not False
        # A pinned Java checkout is materialized locally by the plugin.
        or (role != "java" and record.get("local") is not False)
    ):
        raise ValueError(f"{role} source differs from BOM")


def _files(root: Path, row: dict[str, Any], artifact: str | None) -> None:
    records = row.get("files")
    if (
        row.get("artifact") != artifact
        or not isinstance(records, list)
        or bool(records) != bool(artifact)
    ):
        raise ValueError("Missing or unexpected catalog artifact")
    if not artifact:
        return
    seen = set()
    for entry in records:
        record = require_object(entry, "file")
        relative = record.get("path")
        if (
            not isinstance(relative, str)
            or not relative.startswith(artifact)
            or relative in seen
        ):
            raise ValueError("Unexpected catalog artifact path")
        path = _check_path(root, relative)
        if path.relative_to(root).as_posix() != relative or digest_path(path)[
            7:
        ] != record.get("sha256"):
            raise ValueError(f"Invalid catalog artifact {relative}")
        seen.add(relative)
    executable = "application" if row["mode"] == "native" else "app.jar"
    if artifact + executable not in seen:
        raise ValueError(f"Missing executable in {artifact}")


def _verify_report(
    report: Path,
    recipe: Path,
    group: dict,
    pins: dict,
    commit: str,
) -> dict[str, str]:
    profile = group["recipe"]
    if report.is_symlink() or report.parent.resolve() != report.parent:
        raise ValueError("Unsafe catalog distribution path")
    data = require_object(
        json.loads(report.read_bytes(), object_pairs_hook=unique_json_object),
        "distribution",
    )
    if any(data.get(key) != group[key] for key in ("architecture", "registry", "tag")):
        raise ValueError("Unexpected catalog release parameters")
    if data.get("recipe") != {
        "name": profile["name"],
        "schemaVersion": 3,
        "sha256": digest_path(recipe)[7:],
    }:
        raise ValueError("Unexpected catalog recipe identity")
    dist = read_distribution(
        report,
        recipe=recipe,
        tag=group["tag"],
        published=False,
        allow_files=True,
        expected_source={"revision": commit, "dirty": False},
    )
    ids = {}
    seen_files: set[str] = set()
    for component, row in zip(dist.components, data["components"], strict=True):
        server = component.kind == "control-plane"
        owner = "java" if server else "functions"
        if component.kind == "service" and component.sdk == "dockerfile":
            owner = "sdks"
            source = require_object(component.source, "SDK service source")
            if (
                "images" in group
                and source.get("subdir") != group["images"]["watchdog"]["context"]
            ):
                raise ValueError("Unexpected watchdog source directory")
        _pin(component.source, pins.get(owner), owner)
        if owner == "functions":
            _pin(row.get("sdkSource"), pins.get("sdks"), "sdks")
        if "images" in group:
            # Only the historical catalog planner owns a native builder policy.
            metadata = _report_metadata(
                component.kind,
                row | {"build": {"mode": component.mode, "variant": component.variant}},
            )
            if component.native != metadata.get("native"):
                raise ValueError(f"Native policy differs for {component.name}")
            artifact = metadata["artifact"]
        else:
            artifact = component.artifact
            if component.mode in ("native", "jvm") and not artifact:
                raise ValueError(f"Missing artifact for {component.name}")
            if artifact is not None and (
                not isinstance(artifact, str) or not artifact.endswith("/")
            ):
                raise ValueError("Invalid release artifact directory")
        if any(record.path in seen_files for record in component.files):
            raise ValueError("Duplicate distribution file across components")
        seen_files.update(record.path for record in component.files)
        _files(report.parent, row, artifact)
        if component.image:
            ids[component.image.reference] = sha256_digest(component.image.id)
    return ids


def _verify_images(ids: dict[str, str], refs: set[str] | None, arch: str) -> None:
    if refs is not None and ids.keys() != refs:
        raise ValueError("Built references differ from the selected release group")
    for ref, expected in ids.items():
        try:
            actual = _docker(
                "image", "inspect", "--format", "{{.Os}}|{{.Architecture}}|{{.Id}}", ref
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError(
                f"Cannot inspect local image {ref}. Load it on this worker first."
            ) from error
        if actual != f"linux|{arch}|{expected}":
            raise ValueError(f"Local image identity or architecture changed for {ref}")


def run_profile_task(
    root: Path, revision: str, profile: Path, group: dict, output: Path | None
) -> Path | None:
    """Pass the original profile to one public task in a disposable checkout."""
    arch, registry, tag = group["architecture"], group["registry"], group["tag"]
    with TemporaryDirectory() as tmp:
        project = Path(tmp).resolve() / "platform"
        _checkout(root, revision, project)
        args = (
            "./gradlew",
            "assembleRecipe" if output else "validateRecipe",
            f"-Precipe={project / profile}",
            f"-PrecipeTag={tag}",
            f"-PrecipeArchitecture={arch}",
            f"-PrecipeRegistry={registry}",
        )
        if output is not None:
            if (
                output.exists()
                or output.is_symlink()
                or output.resolve().is_relative_to(root)
            ):
                raise ValueError("Choose a new --output outside the platform checkout")
            # Guard only the local tags explicitly named in the input YAML.
            spec = group["recipe"]
            items = [
                spec["controlPlane"],
                *spec.get("functions", []),
                *spec.get("services", []),
            ]
            refs = {
                f"{registry}/{item['container']['image']}:{tag}"
                for item in items
                if "container" in item
            }
            _preflight(arch, refs)
            output = output.resolve()
            output.mkdir(parents=True)
            args += (f"-PrecipeOutput={output}",)
        env = {
            k: v
            for k, v in os.environ.items()
            if k != "NANOFAAS_PLUGIN_DIR"
            and not k.startswith("ORG_GRADLE_PROJECT_recipe")
        }
        _gradle(project, args, env)
        if git_state(project) != git_state(root):
            raise ValueError("Platform checkout changed while running Gradle")
    return output / "distribution.json" if output else None


def assemble_catalog(
    platform_root: Path,
    java: Path,
    functions: Path,
    sdks: Path,
    architecture: str,
    flavor: str,
    output: Path,
) -> Path:
    """Replan and issue a receipt only after verification."""
    if architecture not in DEFAULT_ARCHITECTURES or flavor not in {
        "jvm",
        "native",
        "default",
    }:
        raise ValueError("Choose amd64 or arm64 and jvm, native or default")
    if output.exists() or output.is_symlink():
        raise ValueError(f"Output already exists at {output}")
    output = output.resolve()
    if any(
        output.is_relative_to(p.resolve())
        for p in (platform_root, java, functions, sdks)
    ):
        raise ValueError("Choose an output outside the source checkouts")
    state = git_state(platform_root)
    if not state.clean or not (platform_root / ".git").exists():
        raise ValueError("Expected a clean platform checkout")
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        project, sdk = root / "platform", root / "sdks"
        _checkout(platform_root, state.commit, project)
        bom = project / "bom.yaml"
        plan = plan_catalog_release(bom, java, functions, sdks)
        _check_plugin_pin(project, "nanofaasPluginVersion", plan["pluginVersion"])
        group = plan["architectures"][architecture][flavor]
        if group["blockedImages"]:
            raise ValueError(group["blockReason"])
        if _version(plan["pluginVersion"]) <= (0, 1, 10):
            raise ValueError(
                "This plugin lacks architecture evidence for static profiles"
            )
        refs = {item["image"] for item in group["images"].values()}
        _preflight(architecture, refs)
        pins = plan["sources"]
        sdk_rev = pins["sdks"]["rev"]
        _checkout(sdks, sdk_rev, sdk)
        output.mkdir(parents=True)
        recipe = project / "recipes/release" / f"{flavor}.yaml"
        recipe_hash = digest_path(recipe)
        if (
            plan["platformCommit"] != state.commit
            or recipe_hash != group["profileSha256"]
        ):
            raise ValueError("Platform release profile changed before assembly")
        report = output / "assembly" / "distribution.json"
        argv = (
            *recipe_command(
                "assembleRecipe",
                recipe=str(recipe),
                output=str(report.parent),
                tag=group["tag"],
            ),
            f"-PrecipeArchitecture={architecture}",
            f"-PrecipeRegistry={group['registry']}",
        )
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("ORG_GRADLE_PROJECT_nanofaas")
            and k != "NANOFAAS_PLUGIN_DIR"
        }
        env.update(
            ORG_GRADLE_PROJECT_nanofaasProtocolSdkDir=str(sdk),
            ORG_GRADLE_PROJECT_nanofaasProtocolSdkRevision=sdk_rev,
        )
        _gradle(project, argv, env)
        if (
            digest_path(recipe) != recipe_hash
            or digest_path(bom)[7:] != plan["bomSha256"]
        ):
            raise ValueError("Recipe or BOM changed during assembly")
        report_hash = digest_path(report)
        ids = _verify_report(report, recipe, group, pins, state.commit)
        _verify_images(ids, refs, architecture)
        sdk_state = git_state(sdk)
        if (
            git_state(project) != state
            or not sdk_state.clean
            or sdk_state.commit != sdk_rev
        ):
            raise ValueError("Staged sources changed during assembly")
        if digest_path(report) != report_hash or digest_path(recipe) != recipe_hash:
            raise ValueError("Distribution inputs changed during image verification")
        receipt = output / "receipt.json"
        record = {
            "scope": "local-assembly",
            "platformCommit": state.commit,
            "bomSha256": plan["bomSha256"],
            "pluginVersion": plan["pluginVersion"],
            "sources": pins,
            "architecture": architecture,
            "flavor": flavor,
            "registry": group["registry"],
            "tag": group["tag"],
            "images": ids,
            "profileSha256": group["profileSha256"],
            "recipeSha256": recipe_hash,
            "distributionSha256": report_hash,
        }
        pending = output / "receipt.tmp"
        pending.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
        pending.replace(receipt)
        return receipt
