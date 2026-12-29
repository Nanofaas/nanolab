from __future__ import annotations

import inspect
import shutil
from pathlib import Path

import pytest

from nanolab.plans.validate import platform_root
from nanolab.release import versioning
from nanolab.release.versioning import (
    normalize_version,
    prepare_version,
    read_project_version,
    verify_version_consistency,
)
from tests.conftest import source_contract_root

pytestmark = pytest.mark.nanofaas

NANOFAAS_ROOT = source_contract_root()
VERSION_FILE = (
    Path("gradle.properties")
    if "gradleProperty('nanofaasCoreVersion')"
    in (NANOFAAS_ROOT / "build.gradle").read_text()
    else Path("build.gradle")
)
CURATED_FILES = (
    VERSION_FILE,
    Path("deploy/helm/nanofaas/Chart.yaml"),
    Path("deploy/helm/nanofaas/values.yaml"),
    Path("deploy/k8s/control-plane-deployment.yaml"),
    Path(
        "clients/cli/src/test/java/it/unimib/datai/nanofaas/cli/commands/RootCommandTest.java"
    ),
    Path(
        "platform/control-plane/core/http/cli/src/test/java/it/unimib/datai/nanofaas"
        "/cli/commands/controlplane/ControlPlaneCommandTest.java"
    ),
    Path("platform/control-plane/core/http/api/openapi/core.yaml"),
    Path("platform/modules/build-metadata/README.md"),
)


def _bump_minor(version: str) -> str:
    major, minor, _patch = (int(part) for part in version.split("."))
    return f"{major}.{minor + 1}.0"


# Read from the checkout rather than pinned here. These tests copy the live
# nanoFaaS tree, so a hard-coded version makes every release break them: eleven
# failed the moment 0.17.1 was prepared, none of them pointing at a real defect.
CURRENT_VERSION = read_project_version(NANOFAAS_ROOT)
NEXT_VERSION = _bump_minor(CURRENT_VERSION)
# Safe forever: project versions only ever increase, so a fixed older one stays older.
OLDER_VERSION = "0.16.9"


@pytest.fixture
def source_tree(tmp_path: Path) -> Path:
    for relative_path in {*CURATED_FILES, Path("build.gradle")}:
        destination = tmp_path / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        source = NANOFAAS_ROOT / relative_path
        if not source.exists() and relative_path.is_relative_to("deploy/helm"):
            source = (platform_root(NANOFAAS_ROOT) or NANOFAAS_ROOT) / relative_path
        if not source.exists() and relative_path.is_relative_to("deploy/k8s"):
            # This fixture also exercises historical checkouts after the manifest moves.
            destination.write_text(
                f"image: nanofaas/control-plane:v{CURRENT_VERSION}\n"
            )
        else:
            shutil.copy2(source, destination)
    sentinel = tmp_path / "docs" / "release-sentinel.txt"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text("must remain unchanged\n", encoding="utf-8")
    return tmp_path


def test_normalize_version_returns_plain_and_image_tag() -> None:
    assert normalize_version("v0.18.0") == ("0.18.0", "v0.18.0")
    assert normalize_version("0.18.0") == ("0.18.0", "v0.18.0")


@pytest.mark.parametrize("value", ["", "v0.18", "0.18.0-rc1", "v0.18.0.1", "v01.18.0"])
def test_normalize_version_rejects_invalid_versions(value: str) -> None:
    with pytest.raises(ValueError, match="version"):
        normalize_version(value)


def test_read_project_version_reads_root_gradle_version(source_tree: Path) -> None:
    assert read_project_version(source_tree) == CURRENT_VERSION


def test_verify_version_consistency_returns_current_version(source_tree: Path) -> None:
    assert verify_version_consistency(source_tree) == CURRENT_VERSION


def test_prepare_version_before_http_module(source_tree: Path) -> None:
    http = source_tree / "platform/control-plane/core/http"
    shutil.copytree(http / "cli", source_tree / "clients/cli", dirs_exist_ok=True)
    shutil.copytree(http / "api/openapi", source_tree / "openapi")
    http.rename(source_tree / "archived-http")
    prepare_version(source_tree, NEXT_VERSION)
    assert verify_version_consistency(source_tree) == NEXT_VERSION


def test_prepare_version_without_helm(source_tree: Path) -> None:
    shutil.rmtree(source_tree / "deploy/helm")
    prepare_version(source_tree, NEXT_VERSION)
    assert verify_version_consistency(source_tree) == NEXT_VERSION
    assert not (source_tree / "deploy/helm").exists()


def test_verify_version_consistency_rejects_mismatched_source_tree(
    source_tree: Path,
) -> None:
    chart = source_tree / "deploy/helm/nanofaas/Chart.yaml"
    chart.write_text(
        chart.read_text(encoding="utf-8").replace(
            f"version: {CURRENT_VERSION}", f"version: {OLDER_VERSION}"
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=r"Chart\.yaml"):
        verify_version_consistency(source_tree)


def test_prepare_property_version_preserves_provider_and_other_pins(
    source_tree: Path,
) -> None:
    script = source_tree / "build.gradle"
    provider = "version = providers.gradleProperty('nanofaasCoreVersion').get()\n"
    script.write_text(provider)
    properties = source_tree / "gradle.properties"
    other = f"otherVersion={CURRENT_VERSION}\n"
    properties.write_text(other + f"nanofaasCoreVersion = {CURRENT_VERSION}\n")
    changed = prepare_version(source_tree, NEXT_VERSION)
    assert properties in changed and script not in changed
    assert script.read_text() == provider
    assert properties.read_text() == other + f"nanofaasCoreVersion = {NEXT_VERSION}\n"
    assert verify_version_consistency(source_tree) == NEXT_VERSION


def test_reject_stale_control_plane_tag(source_tree: Path) -> None:
    values = source_tree / "deploy/helm/nanofaas/values.yaml"
    text = values.read_text()
    tag = 'tag: ""' if 'tag: ""' in text else f"tag: v{CURRENT_VERSION}"
    values.write_text(text.replace(tag, "tag: v0.0.1", 1))
    with pytest.raises(ValueError, match=r"values\.yaml"):
        verify_version_consistency(source_tree)


@pytest.mark.parametrize(
    "relative",
    [
        "tools/fn-init/src/fn_init/main.py",
        "runtimes/watchdog/Cargo.toml",
        "runtimes/watchdog/Cargo.lock",
        "sdks/python/pyproject.toml",
        "sdks/python/uv.lock",
        "functions/python/mlimage/uv.lock",
    ],
)
def test_prepare_version_leaves_external_catalog_files_untouched(
    source_tree: Path, relative: str
) -> None:
    path = source_tree / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    original = f'version = "{CURRENT_VERSION}"\n'
    path.write_text(original, encoding="utf-8")
    assert path not in prepare_version(source_tree, NEXT_VERSION)
    assert path.read_text(encoding="utf-8") == original


def test_prepare_version_updates_each_curated_location_without_reformatting(
    source_tree: Path,
) -> None:
    before = {
        relative_path: (source_tree / relative_path).read_text(encoding="utf-8")
        for relative_path in CURATED_FILES
    }

    changed = prepare_version(source_tree, f"v{NEXT_VERSION}")

    assert changed == tuple(
        source_tree / relative_path for relative_path in CURATED_FILES
    )
    for relative_path, original in before.items():
        updated = (source_tree / relative_path).read_text(encoding="utf-8")
        if relative_path == Path("gradle.properties"):
            assert updated == original.replace(
                f"nanofaasCoreVersion={CURRENT_VERSION}",
                f"nanofaasCoreVersion={NEXT_VERSION}",
            )
        else:
            assert updated == versioning._version_pattern(CURRENT_VERSION).sub(
                NEXT_VERSION, original
            )
    assert verify_version_consistency(source_tree) == NEXT_VERSION


def test_prepare_version_ignores_other_versions_in_curated_files(
    source_tree: Path,
) -> None:
    chart = source_tree / "deploy/helm/nanofaas/Chart.yaml"
    extra = f"# pin >={CURRENT_VERSION} and {CURRENT_VERSION}1\n"
    chart.write_text(chart.read_text() + extra)
    prepare_version(source_tree, NEXT_VERSION)
    assert chart.read_text().endswith(extra)


def test_prepare_version_leaves_non_curated_sentinel_unchanged(
    source_tree: Path,
) -> None:
    sentinel = source_tree / "docs" / "release-sentinel.txt"
    before = sentinel.read_bytes()

    prepare_version(source_tree, NEXT_VERSION)

    assert sentinel.read_bytes() == before


def test_prepare_version_rejects_scope_changes_when_final_consistency_check_fails(
    source_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel = source_tree / "docs" / "release-sentinel.txt"
    checks = 0
    original_verify = versioning.verify_version_consistency

    def verify(repo_root: Path) -> str:
        nonlocal checks
        checks += 1
        if checks == 1:
            return original_verify(repo_root)
        sentinel.write_text("unexpected verification output\n", encoding="utf-8")
        raise RuntimeError("simulated final consistency failure")

    monkeypatch.setattr(versioning, "verify_version_consistency", verify)

    with pytest.raises(ValueError, match="outside curated") as error:
        prepare_version(source_tree, NEXT_VERSION)

    assert isinstance(error.value.__cause__, RuntimeError)


def test_prepare_version_exposes_only_the_required_public_parameters() -> None:
    assert tuple(inspect.signature(prepare_version).parameters) == (
        "repo_root",
        "requested",
    )


@pytest.mark.parametrize(
    "requested",
    [CURRENT_VERSION, f"v{CURRENT_VERSION}", OLDER_VERSION, "not-a-version"],
)
def test_prepare_version_rejects_invalid_or_nonincrementing_versions(
    source_tree: Path,
    requested: str,
) -> None:
    with pytest.raises(ValueError, match=r"invalid version|must be newer"):
        prepare_version(source_tree, requested)


def test_prepare_version_rejects_unexpected_replacement_count_without_writing(
    source_tree: Path,
) -> None:
    values = source_tree / "deploy/helm/nanofaas/values.yaml"
    original = values.read_text(encoding="utf-8")
    values.write_text(
        original + f"\n# stale image: v{CURRENT_VERSION}\n", encoding="utf-8"
    )
    before = {
        relative_path: (source_tree / relative_path).read_bytes()
        for relative_path in CURATED_FILES
    }

    with pytest.raises(ValueError, match="replacement count"):
        prepare_version(source_tree, NEXT_VERSION)

    assert {
        relative_path: (source_tree / relative_path).read_bytes()
        for relative_path in CURATED_FILES
    } == before


def test_failed_verification_restores_files_for_retry(
    source_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = {path: (source_tree / path).read_bytes() for path in CURATED_FILES}
    verify = versioning.verify_version_consistency

    def reject_update(root: Path) -> str:
        checked = verify(root)
        if checked == NEXT_VERSION:
            raise ValueError("simulated failure")
        return checked

    with monkeypatch.context() as patch:
        patch.setattr(versioning, "verify_version_consistency", reject_update)
        with pytest.raises(ValueError, match="simulated failure"):
            prepare_version(source_tree, NEXT_VERSION)
    assert {path: (source_tree / path).read_bytes() for path in CURATED_FILES} == before
    prepare_version(source_tree, NEXT_VERSION)
    assert verify(source_tree) == NEXT_VERSION


def test_packaging_only_release(source_tree: Path) -> None:
    shutil.rmtree(source_tree / "deploy")
    (source_tree / "packaging").mkdir()
    (source_tree / "packaging/Dockerfile.jvm").touch()
    prepare_version(source_tree, NEXT_VERSION)
    assert verify_version_consistency(source_tree) == NEXT_VERSION
    assert not (source_tree / "deploy").exists()


@pytest.mark.parametrize(
    "missing",
    ["deploy/k8s/control-plane-deployment.yaml", "deploy/helm/nanofaas/Chart.yaml"],
)
def test_incomplete_legacy_release(source_tree: Path, missing: str) -> None:
    (source_tree / "packaging").mkdir()
    (source_tree / "packaging/Dockerfile.jvm").touch()
    (source_tree / missing).unlink()
    with pytest.raises(FileNotFoundError):
        prepare_version(source_tree, NEXT_VERSION)
    assert read_project_version(source_tree) == CURRENT_VERSION
