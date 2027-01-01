"""Run the requested Gradle task and check the resulting local artifacts."""

import os
import platform
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from nanolab.tasks.distribution import _check_path
from nanolab.tasks.recipes.multiarch import sha256_digest
from nanolab.tasks.recipes.workflow import (
    RecipeComponent,
    RecipeDistribution,
    RecipeImage,
    read_distribution_report,
    require_object,
)
from nanolab.workspace.source import digest_path, git_state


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
    subprocess.run(
        argv, cwd=root, env=env, stdout=sys.stderr, check=True, timeout=4 * 3600
    )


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


def _files(
    root: Path, component: RecipeComponent[RecipeImage | None], artifact: str | None
) -> None:
    if component.artifact != artifact or bool(component.files) != bool(artifact):
        raise ValueError("Missing or unexpected catalog artifact")
    if not artifact:
        return
    seen = set()
    for record in component.files:
        relative = record.path
        if not relative.startswith(artifact) or relative in seen:
            raise ValueError("Unexpected catalog artifact path")
        path = _check_path(root, relative)
        if (
            path.relative_to(root).as_posix() != relative
            or digest_path(path)[7:] != record.sha256
        ):
            raise ValueError(f"Invalid catalog artifact {relative}")
        seen.add(relative)
    executable = {
        "native": "application",
        "rust": "nanofaas-control-plane",
    }.get(component.mode or "", "app.jar")
    if artifact + executable not in seen:
        raise ValueError(f"Missing executable in {artifact}")
    staged = {
        path.relative_to(root).as_posix()
        for path in (root / artifact).rglob("*")
        if path.is_symlink() or not path.is_dir()
    }
    if staged != seen:
        raise ValueError(
            f"Artifact inventory mismatch in {artifact}: {sorted(staged ^ seen)}"
        )


def _verify_report(
    report: Path,
    recipe: Path,
    group: dict,
    pins: dict,
    commit: str,
) -> tuple[RecipeDistribution[RecipeImage | None], dict[str, str]]:
    profile = group["recipe"]
    if report.is_symlink() or report.parent.resolve() != report.parent:
        raise ValueError("Unsafe catalog distribution path")
    dist, data = read_distribution_report(
        report,
        recipe=recipe,
        tag=group["tag"],
        published=False,
        allow_files=True,
        expected_source={"revision": commit, "dirty": False},
    )
    if any(data.get(key) != group[key] for key in ("architecture", "registry")):
        raise ValueError("Unexpected catalog release parameters")
    identity = require_object(data.get("recipe"), "recipe")
    if identity != {
        "name": profile["name"],
        "schemaVersion": 3,
        "sha256": dist.recipe_sha256,
    }:
        raise ValueError("Unexpected catalog recipe identity")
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
            _pin(component.sdk_source, pins.get("sdks"), "sdks")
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
        if "files" not in row:
            raise ValueError("Missing catalog file inventory")
        _files(report.parent, component, artifact)
        if server and component.mode == "rust":
            rust = require_object(component.rust, "Rust metadata")
            machine = {"amd64": "x86_64", "arm64": "aarch64"}[group["architecture"]]
            binary = next(
                f
                for f in component.files
                if f.path == "control-plane/nanofaas-control-plane"
            )
            if (
                rust.get("sourceCommit") != pins["rust"]["rev"]
                or rust.get("target") != f"{machine}-unknown-linux-gnu"
                or rust.get("binarySha256") != binary.sha256
            ):
                raise ValueError("Wrong Rust build metadata")
        if component.image:
            ids[component.image.reference] = sha256_digest(component.image.id)
    return dist, ids


def _verify_images(ids: dict[str, str], arch: str) -> None:
    if not ids:
        return
    try:
        # Docker emits one line per reference, in argument order.
        actual = _docker(
            "image",
            "inspect",
            "--format",
            "{{.Os}}|{{.Architecture}}|{{.Id}}",
            "--",
            *ids,
        ).splitlines()
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(
            "Cannot inspect local images. Load them on this worker first."
        ) from error
    if len(actual) != len(ids):
        raise ValueError("Incomplete Docker image inventory")
    for (ref, expected), observed in zip(ids.items(), actual, strict=True):
        if observed != f"linux|{arch}|{expected}":
            raise ValueError(f"Local image identity or architecture changed for {ref}")


@contextmanager
def staged_output(output: Path | None, root: Path) -> Iterator[Path | None]:
    """Keep the requested destination free until the entire build verifies."""
    if output is None:
        yield None
        return
    if output.exists() or output.is_symlink() or output.resolve().is_relative_to(root):
        raise ValueError("Choose a new --output outside the platform checkout")
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "build"
        stage.mkdir()
        yield stage
        if output.exists() or output.is_symlink():
            raise ValueError("Output appeared while building")
        stage.rename(output)


def run_profile_task(
    root: Path, revision: str, profile: Path, group: dict, output: Path | None
) -> Path | None:
    """Pass the original profile to one public task in a disposable checkout."""
    arch, registry, tag = group["architecture"], group["registry"], group["tag"]
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"NANOFAAS_PLUGIN_DIR", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS"}
        and not k.startswith(
            (
                "ORG_GRADLE_PROJECT_recipe",
                "ORG_GRADLE_PROJECT_nanofaasPlugin",
                "CARGO_PROFILE_RELEASE_",
            )
        )
    }
    properties = (
        Path(env.get("GRADLE_USER_HOME", Path.home() / ".gradle")) / "gradle.properties"
    )
    if properties.is_file() and any(
        line.lstrip().startswith(("nanofaasPluginDir", "nanofaasPluginVersion"))
        for line in properties.read_text().splitlines()
    ):
        raise ValueError(f"Remove plugin overrides in {properties} before release")
    if output is not None:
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
            args += (f"-PrecipeOutput={output}",)
        _gradle(project, args, env)
        if git_state(project) != git_state(root):
            raise ValueError("Platform checkout changed while running Gradle")
    return output / "distribution.json" if output else None
