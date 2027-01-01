"""Read the Java project version and normalize container tags."""

import re
from pathlib import Path

_VERSION_PATTERN = re.compile(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\Z")
_GRADLE_VERSION_PATTERN = re.compile(r"(?m)^\s*version\s*=\s*'([^']+)'\s*$")
_PROVIDER = re.compile(
    r"(?m)^\s*version\s*=\s*providers\.gradleProperty\('nanofaasCoreVersion'\)\.get\(\)\s*$"
)
_CORE_PROPERTY = re.compile(r"(?m)^([ \t]*nanofaasCoreVersion[ \t]*=[ \t]*)([^\r\n]*)$")
_PROPERTIES = Path("gradle.properties")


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
