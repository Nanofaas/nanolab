from __future__ import annotations

import inspect
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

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
    Path("runtimes/watchdog/Cargo.toml"),
    Path("runtimes/watchdog/Cargo.lock"),
    Path("sdks/python/pyproject.toml"),
    Path("sdks/python/uv.lock"),
    Path("functions/python/mlimage/uv.lock"),
    Path("functions/python/qr-code/uv.lock"),
    Path("functions/python/roman-numeral/uv.lock"),
    Path(
        "clients/cli/src/test/java/it/unimib/datai/nanofaas/cli/commands/RootCommandTest.java"
    ),
    Path(
        "clients/cli/src/test/java/it/unimib/datai/nanofaas/cli/commands"
        "/controlplane/ControlPlaneCommandTest.java"
    ),
    Path("openapi/core.yaml"),
    Path("platform/modules/build-metadata/README.md"),
)
LOCKFILE_COMMANDS = (
    (
        ("cargo", "check"),
        Path("runtimes/watchdog"),
        Path("runtimes/watchdog/Cargo.lock"),
    ),
    (("uv", "lock"), Path("sdks/python"), Path("sdks/python/uv.lock")),
    (
        ("uv", "lock"),
        Path("functions/python/mlimage"),
        Path("functions/python/mlimage/uv.lock"),
    ),
    (
        ("uv", "lock"),
        Path("functions/python/qr-code"),
        Path("functions/python/qr-code/uv.lock"),
    ),
    (
        ("uv", "lock"),
        Path("functions/python/roman-numeral"),
        Path("functions/python/roman-numeral/uv.lock"),
    ),
)


def _bump_minor(version: str) -> str:
    major, minor, _patch = (int(part) for part in version.split("."))
    return f"{major}.{minor + 1}.0"


def _bump_patch(version: str) -> str:
    major, minor, patch = (int(part) for part in version.split("."))
    return f"{major}.{minor}.{patch + 1}"


# Read from the checkout rather than pinned here. These tests copy the live
# nanoFaaS tree, so a hard-coded version makes every release break them: eleven
# failed the moment 0.17.1 was prepared, none of them pointing at a real defect.
CURRENT_VERSION = read_project_version(NANOFAAS_ROOT)
NEXT_VERSION = _bump_minor(CURRENT_VERSION)
NEXT_PATCH_VERSION = _bump_patch(CURRENT_VERSION)
# Safe forever: project versions only ever increase, so a fixed older one stays older.
OLDER_VERSION = "0.16.9"


@pytest.fixture
def source_tree(tmp_path: Path) -> Path:
    for relative_path in {*CURATED_FILES, Path("build.gradle")}:
        destination = tmp_path / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(NANOFAAS_ROOT / relative_path, destination)
    sentinel = tmp_path / "docs" / "release-sentinel.txt"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text("must remain unchanged\n", encoding="utf-8")
    return tmp_path


def lockfile_runner(
    repo_root: Path, calls: list[tuple[tuple[str, ...], Path]]
) -> Callable[[tuple[str, ...], Path], None]:
    lockfiles = {cwd: lockfile for _, cwd, lockfile in LOCKFILE_COMMANDS}

    def run(command: tuple[str, ...], cwd: Path) -> None:
        calls.append((command, cwd.relative_to(repo_root)))
        lockfile = repo_root / lockfiles[cwd.relative_to(repo_root)]
        assert CURRENT_VERSION in lockfile.read_text(encoding="utf-8")
        lockfile.write_text(
            # Same whole-version match production uses: a plain replace would
            # rewrite any dependency pinned at a version starting with ours.
            versioning._version_pattern(CURRENT_VERSION).sub(
                NEXT_VERSION, lockfile.read_text(encoding="utf-8")
            ),
            encoding="utf-8",
        )

    return run


def install_lockfile_runner(
    monkeypatch: pytest.MonkeyPatch,
    repo_root: Path,
    calls: list[tuple[tuple[str, ...], Path]],
) -> None:
    monkeypatch.setattr(versioning, "_run_command", lockfile_runner(repo_root, calls))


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
    source_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = source_tree / "build.gradle"
    provider = "version = providers.gradleProperty('nanofaasCoreVersion').get()\n"
    script.write_text(provider)
    properties = source_tree / "gradle.properties"
    other = f"otherVersion={CURRENT_VERSION}\n"
    properties.write_text(other + f"nanofaasCoreVersion = {CURRENT_VERSION}\n")
    install_lockfile_runner(monkeypatch, source_tree, [])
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


def test_prepare_version_leaves_bundled_generator_untouched(
    source_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    generator = source_tree / "tools/fn-init/src/fn_init/main.py"
    generator.parent.mkdir(parents=True)
    original = f'SDK_VERSION = "{CURRENT_VERSION}"\n'
    generator.write_text(original, encoding="utf-8")
    install_lockfile_runner(monkeypatch, source_tree, [])

    prepare_version(source_tree, NEXT_VERSION)

    assert generator.read_text(encoding="utf-8") == original


def test_prepare_version_updates_each_curated_location_without_reformatting(
    source_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = {
        relative_path: (source_tree / relative_path).read_text(encoding="utf-8")
        for relative_path in CURATED_FILES
    }

    install_lockfile_runner(monkeypatch, source_tree, [])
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


def test_prepare_version_ignores_dependency_pins_that_start_with_the_new_version(
    source_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dependency pinned at a longer version starting with ours must not count.

    The real case: releasing 0.17.1 found `ring 0.17.14` in the watchdog
    lockfile beside our own pin, so a substring search reported two hits where
    one was expected and aborted the release.
    """
    lockfile = source_tree / "runtimes" / "watchdog" / "Cargo.lock"
    # A pin the target version is a strict prefix of, whatever the target is today.
    colliding_pin = (
        f'\n[[package]]\nname = "colliding-dep"\nversion = "{NEXT_PATCH_VERSION}4"\n'
    )
    lockfile.write_text(
        lockfile.read_text(encoding="utf-8") + colliding_pin, encoding="utf-8"
    )

    def bump_lockfiles(_command: tuple[str, ...], cwd: Path) -> None:
        for _, relative_cwd, relative_lockfile in LOCKFILE_COMMANDS:
            if cwd.relative_to(source_tree) != relative_cwd:
                continue
            path = source_tree / relative_lockfile
            path.write_text(
                versioning._version_pattern(CURRENT_VERSION).sub(
                    NEXT_PATCH_VERSION, path.read_text(encoding="utf-8")
                ),
                encoding="utf-8",
            )

    monkeypatch.setattr(versioning, "_run_command", bump_lockfiles)

    prepare_version(source_tree, NEXT_PATCH_VERSION)

    assert verify_version_consistency(source_tree) == NEXT_PATCH_VERSION
    assert colliding_pin in lockfile.read_text(encoding="utf-8")


def test_prepare_version_ignores_a_dependency_pinned_at_the_target_version(
    source_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dependency can sit at exactly the version being released.

    The watchdog lockfile pins `base64 0.22.1`, which is the release right
    after 0.22.0. Nothing about the number tells that pin apart from ours, so
    counting every occurrence aborts a release on a file nobody edited by hand.
    """
    lockfile = source_tree / "runtimes" / "watchdog" / "Cargo.lock"
    colliding_pin = (
        f'\n[[package]]\nname = "colliding-dep"\nversion = "{NEXT_PATCH_VERSION}"\n'
    )
    lockfile.write_text(
        lockfile.read_text(encoding="utf-8") + colliding_pin, encoding="utf-8"
    )

    def bump_lockfiles(_command: tuple[str, ...], cwd: Path) -> None:
        # Regenerate the way cargo and uv do: our own entry, nothing beside it.
        for _, relative_cwd, relative_lockfile in LOCKFILE_COMMANDS:
            if cwd.relative_to(source_tree) != relative_cwd:
                continue
            path = source_tree / relative_lockfile
            package = versioning._LOCKFILE_PACKAGES[relative_lockfile]
            path.write_text(
                versioning._lockfile_pattern(package, CURRENT_VERSION).sub(
                    NEXT_PATCH_VERSION, path.read_text(encoding="utf-8")
                ),
                encoding="utf-8",
            )

    monkeypatch.setattr(versioning, "_run_command", bump_lockfiles)

    prepare_version(source_tree, NEXT_PATCH_VERSION)

    assert verify_version_consistency(source_tree) == NEXT_PATCH_VERSION
    assert colliding_pin in lockfile.read_text(encoding="utf-8")


def test_prepare_version_regenerates_lockfiles_after_primary_edits(
    source_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[str, ...], Path]] = []
    install_lockfile_runner(monkeypatch, source_tree, calls)

    prepare_version(source_tree, NEXT_VERSION)

    assert calls == [(command, cwd) for command, cwd, _ in LOCKFILE_COMMANDS]


def test_prepare_version_leaves_non_curated_sentinel_unchanged(
    source_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel = source_tree / "docs" / "release-sentinel.txt"
    before = sentinel.read_bytes()

    install_lockfile_runner(monkeypatch, source_tree, [])
    prepare_version(source_tree, NEXT_VERSION)

    assert sentinel.read_bytes() == before


def test_prepare_version_rejects_runner_changes_outside_curated_files(
    source_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[str, ...], Path]] = []
    runner = lockfile_runner(source_tree, calls)
    sentinel = source_tree / "docs" / "release-sentinel.txt"

    def run(command: tuple[str, ...], cwd: Path) -> None:
        runner(command, cwd)
        sentinel.write_text("unexpected runner output\n", encoding="utf-8")

    monkeypatch.setattr(versioning, "_run_command", run)

    with pytest.raises(ValueError, match="outside curated") as error:
        prepare_version(source_tree, NEXT_VERSION)

    assert error.value.__cause__ is None


def test_prepare_version_rejects_runner_scope_changes_when_runner_fails(
    source_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel = source_tree / "docs" / "release-sentinel.txt"

    def run(command: tuple[str, ...], cwd: Path) -> None:
        sentinel.write_text("unexpected runner output\n", encoding="utf-8")
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(versioning, "_run_command", run)

    with pytest.raises(ValueError, match="outside curated") as error:
        prepare_version(source_tree, NEXT_VERSION)

    assert isinstance(error.value.__cause__, subprocess.CalledProcessError)


def test_prepare_version_preserves_runner_error_without_scope_changes(
    source_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run(command: tuple[str, ...], cwd: Path) -> None:
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(versioning, "_run_command", run)

    with pytest.raises(subprocess.CalledProcessError):
        prepare_version(source_tree, NEXT_VERSION)


def test_prepare_version_rejects_scope_changes_when_final_consistency_check_fails(
    source_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel = source_tree / "docs" / "release-sentinel.txt"
    checks = 0
    original_verify = versioning.verify_version_consistency
    install_lockfile_runner(monkeypatch, source_tree, [])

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


def test_a_failed_lock_generation_leaves_the_checkout_ready_for_a_retry(
    source_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The primary edits and any lockfile already regenerated are rolled back."""
    curated = {path: (source_tree / path).read_bytes() for path in CURATED_FILES}
    regenerate = lockfile_runner(source_tree, [])
    runs = 0

    def run(command: tuple[str, ...], cwd: Path) -> None:
        nonlocal runs
        runs += 1
        if runs == 2:
            raise subprocess.CalledProcessError(1, command)
        regenerate(command, cwd)

    monkeypatch.setattr(versioning, "_run_command", run)

    with pytest.raises(subprocess.CalledProcessError):
        prepare_version(source_tree, NEXT_VERSION)

    assert {path: (source_tree / path).read_bytes() for path in curated} == curated
    install_lockfile_runner(monkeypatch, source_tree, [])
    prepare_version(source_tree, NEXT_VERSION)
    assert verify_version_consistency(source_tree) == NEXT_VERSION
