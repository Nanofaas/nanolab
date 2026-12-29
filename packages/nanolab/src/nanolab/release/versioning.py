"""Version reading, preparation and consistency checks for a release.

The root Gradle version is the source of truth. Every curated release
location is expected to carry it an exact number of times, so preparation can
rewrite them all and prove that nothing outside those locations changed.
"""

from __future__ import annotations

import hashlib
import os
import re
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
_MANIFEST = Path("deploy/k8s/control-plane-deployment.yaml")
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
    launcher = Path("clients/cli")
    commands = Path("src/test/java/it/unimib/datai/nanofaas/cli/commands")
    http = Path("platform/control-plane/core/http")
    if (repo_root / http).is_dir():
        cli, api = http / "cli", http / "api"
    else:
        cli, api = launcher, Path()
    common = {
        _MANIFEST: 1,
        launcher / commands / "RootCommandTest.java": 1,
        cli / commands / "controlplane/ControlPlaneCommandTest.java": 1,
        api / "openapi/core.yaml": 1,
        Path("platform/modules/build-metadata/README.md"): 1,
    }
    if (repo_root / "packaging/Dockerfile.jvm").is_file() and not (
        repo_root / _MANIFEST.parent
    ).exists():
        del common[_MANIFEST]
    # Only historical checkouts own the chart. A partial chart still fails.
    if not (repo_root / "deploy/helm").exists():
        return {source: 1, **common}
    counts = {
        source: 1,
        _VALUES.with_name("Chart.yaml"): 2,
        _VALUES: 10,  # Function images. The server may inherit Chart.appVersion.
        **common,
    }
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
    counts = _release_counts(repo_root, current)
    originals = {path: (repo_root / path).read_bytes() for path in counts}
    operation_error: BaseException | None = None
    try:
        updates = _prepared_updates(repo_root, current, requested_plain, counts)
        for path, content in updates:
            path.write_text(content, encoding="utf-8")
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
    """Match the full version, excluding longer versions and dependency constraints."""
    return re.compile(rf"(?<![\d.=><~!^]){re.escape(version)}(?![\d.])")


def _count_version(relative_path: Path, text: str, version: str) -> int:
    if relative_path == _PROPERTIES:
        return sum(
            value in (version, f"v{version}")
            for _, value in _CORE_PROPERTY.findall(text)
        )
    return len(_version_pattern(version).findall(text))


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
