"""Read the Java project version through either supported declaration."""

from pathlib import Path

import pytest

from nanolab.release.versioning import read_project_version

PROVIDER = "version = providers.gradleProperty('nanofaasCoreVersion').get()\n"


def test_version_read_is_non_mutating(tmp_path: Path) -> None:
    script = tmp_path / "build.gradle"
    properties = tmp_path / "gradle.properties"
    script.write_text(PROVIDER)
    properties.write_text("otherVersion=1.0.0\nnanofaasCoreVersion=0.24.0\n")
    assert read_project_version(tmp_path) == "0.24.0"
    assert script.read_text() == PROVIDER
    assert properties.read_text() == "otherVersion=1.0.0\nnanofaasCoreVersion=0.24.0\n"
    script.write_text("version = '0.22.0'\n")
    assert read_project_version(tmp_path) == "0.22.0"


@pytest.mark.parametrize(
    ("declarations", "properties"),
    [
        (PROVIDER, ""),
        (PROVIDER, "nanofaasCoreVersion=0.22.0\nnanofaasCoreVersion=0.23.0"),
        (PROVIDER + "version = '0.22.0'\n", "nanofaasCoreVersion=0.24.0"),
        (PROVIDER, "nanofaasCoreVersion=snapshot"),
    ],
)
def test_reject_ambiguous_or_missing_version(tmp_path, declarations, properties):
    (tmp_path / "build.gradle").write_text(declarations)
    (tmp_path / "gradle.properties").write_text(properties)
    with pytest.raises(ValueError, match="version"):
        read_project_version(tmp_path)
