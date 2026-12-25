"""Run the requested Gradle task and check the resulting local artifacts."""

import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from nanolab.release.model import digest_path, git_state
from nanolab.tasks.distribution import _check_path
from nanolab.tasks.recipes.multiarch import sha256_digest, unique_json_object
from nanolab.tasks.recipes.workflow import (
    read_distribution,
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
    executable = {
        "native": "application",
        "rust": "nanofaas-control-plane",
    }.get(row["mode"], "app.jar")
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
    identity = require_object(data.get("recipe"), "recipe")
    if type(identity.get("schemaVersion")) is not int or identity != {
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
    # read_distribution has already matched these keys, modes and image names.
    selected = {
        (kind, item["name"], item["sdk"]): item
        for kind in ("function", "service")
        for item in profile.get(kind + "s", [])
    }
    ids = {}
    seen_files: set[str] = set()
    for component, row in zip(dist.components, data["components"], strict=True):
        server = component.kind == "control-plane"
        item = (
            profile["controlPlane"]
            if server
            else selected[component.kind, component.name, component.sdk]
        )
        owner = component.sdk if server else "functions"
        if "sdkEntry" in item:
            owner = "sdks"
            if row["source"].get("subdir") != "runtimes/watchdog":
                raise ValueError("Unexpected watchdog SDK directory")
        _pin(component.source, pins.get(owner), owner)
        if owner == "functions":
            _pin(row.get("sdkSource"), pins.get("sdks"), "sdks")
        if component.mode == "native":
            build = item["build"]
            policy = dict(require_object(build.get("native", {}), "native policy"))
            if "builder" in build:
                policy["builder"] = build["builder"]
            native = require_object(component.native, "native metadata")
            if any(native.get(key) != value for key, value in policy.items()):
                raise ValueError(f"Native build differs for {component.name}")
        artifact = None
        if server:
            artifact = "control-plane/"
        elif component.mode in ("native", "jvm"):
            artifact = f"{component.kind}s/{component.sdk}/{component.name}/"
        if any(record.path in seen_files for record in component.files):
            raise ValueError("Duplicate distribution file across components")
        seen_files.update(record.path for record in component.files)
        _files(report.parent, row, artifact)
        if component.image:
            ids[component.image.reference] = sha256_digest(component.image.id)
    return ids


def _verify_images(ids: dict[str, str], arch: str) -> None:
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
