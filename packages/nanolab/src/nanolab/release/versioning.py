"""Version reading, preparation and consistency checks for a release.

The root Gradle version is the source of truth. Every curated release
location is expected to carry it an exact number of times, so preparation can
rewrite them all and prove that nothing outside those locations changed.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

import yaml

_VERSION_PATTERN = re.compile(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\Z")
_GRADLE_VERSION_PATTERN = re.compile(r"(?m)^\s*version\s*=\s*'([^']+)'\s*$")
_PROVIDER = re.compile(
    r"(?m)^\s*version\s*=\s*providers\.gradleProperty\('nanofaasCoreVersion'\)\.get\(\)\s*$"
)
_CORE_PROPERTY = re.compile(r"(?m)^([ \t]*nanofaasCoreVersion[ \t]*=[ \t]*)([^\r\n]*)$")
_PROPERTIES = Path("gradle.properties")
_VALUES = Path("deploy/helm/nanofaas/values.yaml")
_COMMON_COUNTS = {
    Path("deploy/helm/nanofaas/Chart.yaml"): 2,
    _VALUES: 10,  # Function images. The server may inherit Chart.appVersion.
    Path("deploy/k8s/control-plane-deployment.yaml"): 1,
    Path("runtimes/watchdog/Cargo.toml"): 1,
    Path("runtimes/watchdog/Cargo.lock"): 1,
    Path("sdks/python/pyproject.toml"): 1,
    Path("sdks/python/uv.lock"): 1,
    Path("functions/python/mlimage/uv.lock"): 1,
    Path("functions/python/qr-code/uv.lock"): 1,
    Path("functions/python/roman-numeral/uv.lock"): 1,
    Path("tools/fn-init/src/fn_init/main.py"): 1,
    Path(
        "clients/cli/src/test/java/it/unimib/datai/nanofaas/cli/commands/RootCommandTest.java"
    ): 1,
    Path(
        "clients/cli/src/test/java/it/unimib/datai/nanofaas/cli/commands"
        "/controlplane/ControlPlaneCommandTest.java"
    ): 1,
    Path("openapi/core.yaml"): 1,
    Path("platform/modules/build-metadata/README.md"): 1,
}
_LOCKFILE_COMMANDS = (
    (("cargo", "check"), Path("runtimes/watchdog")),
    (("uv", "lock"), Path("sdks/python")),
    (("uv", "lock"), Path("functions/python/mlimage")),
    (("uv", "lock"), Path("functions/python/qr-code")),
    (("uv", "lock"), Path("functions/python/roman-numeral")),
)
_LOCKFILE_PACKAGES = {
    Path("runtimes/watchdog/Cargo.lock"): "nanofaas-watchdog",
    Path("sdks/python/uv.lock"): "nanofaas-sdk",
    Path("functions/python/mlimage/uv.lock"): "nanofaas-sdk",
    Path("functions/python/qr-code/uv.lock"): "nanofaas-sdk",
    Path("functions/python/roman-numeral/uv.lock"): "nanofaas-sdk",
}
_LOCKFILES = frozenset(_LOCKFILE_PACKAGES)
_SNAPSHOT_EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".venv",
        "__pycache__",
        "build",
        "node_modules",
        "target",
        "venv",
    }
)


def normalize_version(value: str) -> tuple[str, str]:
    """Return a plain semantic version and its container image tag."""
    match = _VERSION_PATTERN.fullmatch(value)
    if match is None:
        raise ValueError(f"invalid version: {value!r}")
    plain = ".".join(match.groups())
    return plain, f"v{plain}"


def read_project_version(repo_root: Path) -> str:
    """Read the root Gradle project version without rewriting its source."""
    build_gradle = repo_root / "build.gradle"
    script = build_gradle.read_text(encoding="utf-8")
    matches = _GRADLE_VERSION_PATTERN.findall(script)
    provider = _PROVIDER.findall(script)
    if provider:
        properties = repo_root / _PROPERTIES
        if matches or len(provider) != 1 or not properties.is_file():
            raise ValueError(f"expected exactly one project version in {build_gradle}")
        matches = [
            value
            for _, value in _CORE_PROPERTY.findall(
                properties.read_text(encoding="utf-8")
            )
        ]
    if len(matches) != 1:
        raise ValueError(f"expected exactly one project version in {build_gradle}")
    return normalize_version(matches[0])[0]


def _release_counts(repo_root: Path, version: str) -> dict[Path, int]:
    script = (repo_root / "build.gradle").read_text(encoding="utf-8")
    source = _PROPERTIES if _PROVIDER.search(script) else Path("build.gradle")
    counts = {source: 1, **_COMMON_COUNTS}
    try:
        values = yaml.safe_load((repo_root / _VALUES).read_text(encoding="utf-8"))
        tag = values["controlPlane"]["image"]["tag"]
    except (yaml.YAMLError, KeyError, TypeError) as error:
        raise ValueError(f"invalid controlPlane.image.tag in {_VALUES}") from error
    if tag == f"v{version}":
        counts[_VALUES] += 1
    elif tag != "":
        raise ValueError(f"unexpected controlPlane.image.tag in {_VALUES}")
    return counts


def verify_version_consistency(repo_root: Path) -> str:
    """Return the root version once every curated file carries it as expected.

    Counts the version's occurrences in each curated location and raises
    ValueError when any count differs from the one the release expects, since
    a mismatch means preparation would rewrite the wrong number of tags.
    """
    current = read_project_version(repo_root)
    _validate_replacement_counts(
        repo_root, current, _release_counts(repo_root, current)
    )
    return current


def prepare_version(repo_root: Path, requested: str) -> tuple[Path, ...]:
    """Prepare all curated release files for a strictly newer semantic version."""
    current = verify_version_consistency(repo_root)
    requested_plain, _ = normalize_version(requested)
    if _version_key(requested_plain) <= _version_key(current):
        raise ValueError(
            f"requested version {requested_plain} must be newer than {current}"
        )

    before = _snapshot_regular_files(repo_root)
    # Restored on failure, so a failed lock generation leaves a checkout the
    # same command can retry instead of half-bumped version files.
    counts = _release_counts(repo_root, current)
    originals = {path: (repo_root / path).read_bytes() for path in counts}
    operation_error: BaseException | None = None
    try:
        updates = _prepared_updates(repo_root, current, requested_plain, counts)
        for path, content in updates:
            path.write_text(content, encoding="utf-8")
        for command, relative_cwd in _LOCKFILE_COMMANDS:
            _run_command(command, repo_root / relative_cwd)
        verify_version_consistency(repo_root)
    except BaseException as error:
        operation_error = error
        for path, content in originals.items():
            (repo_root / path).write_bytes(content)
        raise
    finally:
        try:
            _ensure_only_curated_files_changed(
                before, _snapshot_regular_files(repo_root), counts
            )
        except ValueError as scope_error:
            if operation_error is not None:
                raise scope_error from operation_error
            raise
    return tuple(repo_root / relative_path for relative_path in counts)


def _version_pattern(version: str) -> re.Pattern[str]:
    """Match a whole version, never one that merely starts with it.

    Lockfiles pin dependency versions beside our own, and a plain substring
    search cannot tell them apart: releasing 0.17.1 finds two hits in
    `runtimes/watchdog/Cargo.lock`, because `ring 0.17.14` starts with it.
    Counting that way aborts a correct release; replacing that way would
    silently rewrite the dependency's pin.

    A dependency constraint at the same version as our own collides the same
    way: `prometheus-client>=0.20.0` must not count as a `0.20.0` occurrence.
    The lookbehind therefore also rejects version-comparison operators, which
    a project-version assignment (`version = "0.20.0"`, `version: 0.20.0`)
    never has immediately before the version.
    """
    return re.compile(rf"(?<![\d.=><~!^]){re.escape(version)}(?![\d.])")


def _lockfile_pattern(package: str, version: str) -> re.Pattern[str]:
    """Match our own pin in a lockfile, never a dependency at the same version.

    `_version_pattern` separates our version from a longer one that merely
    starts with it, but nothing about the number alone separates it from a
    dependency pinned at exactly the same version. The watchdog lockfile
    carries `base64 0.22.1`, which is what the release after 0.22.0 is called,
    so counting that way would abort it. Both lock formats spell a package as a
    `name` line followed by its `version`, so anchoring on the name does.
    """
    return re.compile(
        rf'(?<=name = "{re.escape(package)}"\nversion = "){re.escape(version)}(?=")'
    )


def _count_version(relative_path: Path, text: str, version: str) -> int:
    if relative_path == _PROPERTIES:
        return sum(
            value in (version, f"v{version}")
            for _, value in _CORE_PROPERTY.findall(text)
        )
    package = _LOCKFILE_PACKAGES.get(relative_path)
    pattern = (
        _version_pattern(version)
        if package is None
        else _lockfile_pattern(package, version)
    )
    return len(pattern.findall(text))


def _validate_replacement_counts(
    repo_root: Path, version: str, counts: dict[Path, int]
) -> None:
    for relative_path, expected_count in counts.items():
        path = repo_root / relative_path
        actual_count = _count_version(
            relative_path, path.read_text(encoding="utf-8"), version
        )
        if actual_count != expected_count:
            raise ValueError(
                f"replacement count in {relative_path} is {actual_count}, "
                f"expected {expected_count}"
            )


def _prepared_updates(
    repo_root: Path,
    current: str,
    requested: str,
    counts: dict[Path, int],
) -> tuple[tuple[Path, str], ...]:
    updates: list[tuple[Path, str]] = []
    pattern = _version_pattern(current)
    for relative_path, expected_count in counts.items():
        if relative_path in _LOCKFILES:
            continue
        path = repo_root / relative_path
        source = path.read_text(encoding="utf-8")
        actual_count = _count_version(relative_path, source, current)
        if actual_count != expected_count:
            raise ValueError(
                f"replacement count in {relative_path} is {actual_count}, "
                f"expected {expected_count}"
            )
        if relative_path == _PROPERTIES:
            updated = _CORE_PROPERTY.sub(
                lambda match: match[1] + pattern.sub(requested, match[2]), source
            )
        else:
            updated = pattern.sub(requested, source)
        updates.append((path, updated))
    return tuple(updates)


def _run_command(command: tuple[str, ...], cwd: Path) -> None:
    subprocess.run(command, cwd=cwd, check=True, capture_output=True, text=True)


def _snapshot_regular_files(repo_root: Path) -> dict[Path, str]:
    snapshot: dict[Path, str] = {}
    for directory, subdirectories, filenames in os.walk(repo_root):
        subdirectories[:] = [
            name for name in subdirectories if name not in _SNAPSHOT_EXCLUDED_DIRS
        ]
        base = Path(directory)
        for filename in filenames:
            if filename in _SNAPSHOT_EXCLUDED_DIRS:
                continue
            path = base / filename
            if path.is_file():
                snapshot[path.relative_to(repo_root)] = _file_digest(path)
    return snapshot


def _ensure_only_curated_files_changed(
    before: dict[Path, str], after: dict[Path, str], counts: dict[Path, int]
) -> None:
    changed = sorted(
        path
        for path in before.keys() | after.keys()
        if before.get(path) != after.get(path) and path not in counts
    )
    if changed:
        paths = ", ".join(str(path) for path in changed)
        raise ValueError(f"files outside curated locations changed: {paths}")


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _version_key(version: str) -> tuple[int, int, int]:
    major, minor, patch = version.split(".")
    return int(major), int(minor), int(patch)
