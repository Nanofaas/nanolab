"""The VM receives only the reviewed snapshot coordinates and a receipt."""

import hashlib
import json
from pathlib import Path

import pytest

from nanolab.config.environment import EnvironmentConfig
from nanolab.tasks.containerd_maven import (
    checkout_coordinates,
    remote_repository_path,
    stage_snapshot_repository,
)

COORDINATES = (
    ("io/github/nanofaas", "containerd-java", "0.25.0"),
    ("io/github/nanofaas", "containerd-java-cni", "0.25.0"),
    ("io/github/nanofaas", "libcni-java", "0.24.0"),
)


def _repository(root: Path) -> None:
    for group, artifact, version in COORDINATES:
        folder = root / group / artifact / version
        folder.mkdir(parents=True)
        for suffix in ("jar", "pom"):
            (folder / f"{artifact}-{version}.{suffix}").write_text(
                f"{artifact}-{suffix}"
            )
        (folder / "maven-metadata-local.xml").write_text("metadata")
    (root / "io/github/nanofaas/containerd-java/0.25.0/secret.txt").write_text(
        "should not transfer"
    )
    (root / "com/private").mkdir(parents=True)
    (root / "com/private/credentials.xml").write_text("secret")


def test_stage_snapshot_repository_filters_and_receipts(tmp_path: Path) -> None:
    source = tmp_path / "source"
    target = tmp_path / "staged"
    _repository(source)
    receipt = stage_snapshot_repository(source, target, coordinates=COORDINATES)
    assert not (target / "com").exists()
    assert not (
        target / "io/github/nanofaas/containerd-java/0.25.0/secret.txt"
    ).exists()
    files = json.loads((target / "nanolab-receipt.json").read_text())["files"]
    assert len(files) == 9
    assert receipt["files"] == files
    jar = "io/github/nanofaas/containerd-java/0.25.0/containerd-java-0.25.0.jar"
    assert files[jar] == hashlib.sha256(b"containerd-java-jar").hexdigest()


def test_stage_snapshot_repository_requires_complete_coordinate(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _repository(source)
    (source / "io/github/nanofaas/libcni-java/0.24.0/libcni-java-0.24.0.pom").unlink()
    with pytest.raises(ValueError, match="missing Maven artifact"):
        stage_snapshot_repository(source, tmp_path / "staged", coordinates=COORDINATES)


def test_stage_snapshot_repository_refuses_a_stage_over_64_mib(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _repository(source)
    jar = source / "io/github/nanofaas/libcni-java/0.24.0/libcni-java-0.24.0.jar"
    with jar.open("wb") as stream:
        stream.truncate(64 * 1024 * 1024)
    with pytest.raises(ValueError, match="exceeds 64 MiB"):
        stage_snapshot_repository(source, tmp_path / "staged", coordinates=COORDINATES)


def test_remote_repository_path_is_owned_per_environment(tmp_path: Path) -> None:
    env = EnvironmentConfig.model_validate(
        {
            "provider": "multipass",
            "roles": {"stack": {"name": "fresh-vm", "user": "ubuntu"}},
            "containerdMavenRepository": str(tmp_path),
        }
    )
    path = remote_repository_path(env)
    assert str(path).startswith("/home/ubuntu/nanolab-containerd-maven-")
    assert remote_repository_path(env) == path
    assert path != remote_repository_path(
        EnvironmentConfig.model_validate(
            {
                "provider": "multipass",
                "roles": {"stack": {"name": "fresh-vm"}},
                "containerdMavenRepository": str(tmp_path),
            }
        )
    )


def test_the_readme_names_the_artifacts_and_where_their_versions_are() -> None:
    from nanolab.tasks import containerd_maven

    readme = " ".join(
        (Path(__file__).parents[2] / "README.md").read_text(encoding="utf-8").split()
    )
    for artifact in containerd_maven._ARTIFACTS:
        assert f"`{artifact}`" in readme
    assert f"`{containerd_maven._MANIFESTS[0]}`" in readme


@pytest.mark.parametrize("layout", ["legacy", "current"])
@pytest.mark.parametrize(
    "fault", [None, "bad-rev", "other-group", "wrong-cni", "linked", "missing"]
)
def test_platform_stages_only_dependencies_from_pinned_java(
    tmp_path, monkeypatch, fault, layout
):
    import subprocess

    import yaml

    from nanolab.tasks.containerd_maven import platform_coordinates

    java = tmp_path / "java"
    manifest = java / "deploy/containerd-rootless/dependencies.env"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        "CONTAINERD_JAVA_COORD=io.github.nanofaas:containerd-java:0.26.0\n"
        "CONTAINERD_JAVA_CNI_COORD=io.github.nanofaas:containerd-java-cni:0.26.0\n"
        "LIBCNI_JAVA_COORD=io.github.nanofaas:libcni-java:0.25.0\n"
    )
    original = manifest.read_text()
    if fault == "other-group":
        manifest.write_text(manifest.read_text().replace("io.github.nanofaas", "other"))
    if fault == "wrong-cni":
        manifest.write_text(manifest.read_text().replace("cni:0.26", "cni:0.24"))

    def git(*args):
        return subprocess.check_output(
            [
                "git",
                "-C",
                str(java),
                "-c",
                "user.name=Tests",
                "-c",
                "user.email=test@example.org",
                *args,
            ],
            text=True,
        ).strip()

    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "Record versions")
    legacy = git("rev-parse", "HEAD")
    current = java / "scripts/containerd/dependencies.env"
    current.parent.mkdir(parents=True)
    current.write_text(manifest.read_text())
    manifest.write_text(original.replace("0.26.0", "0.27.0"))
    git("add", ".")
    git("commit", "-qm", "Add new coordinates before removing old location")
    rev = git("rev-parse", "HEAD") if layout == "current" else legacy
    current.write_text("invalid working copy")
    manifest.write_text("uncommitted and deliberately invalid")
    monkeypatch.setenv("NANOFAAS_JAVA_ROOT", str(java))
    pin = "f" * 40 if fault == "bad-rev" else rev
    (tmp_path / "bom.yaml").write_text(
        yaml.safe_dump({"sources": {"java": {"rev": pin}}})
    )
    source = tmp_path / "m2"
    _repository(source)
    for artifact, version in (
        ("containerd-java", "0.26.0"),
        ("containerd-java-cni", "0.26.0"),
        ("libcni-java", "0.25.0"),
    ):
        folder = source / "io/github/nanofaas" / artifact / version
        folder.mkdir(parents=True)
        for suffix in ("jar", "pom"):
            (folder / f"{artifact}-{version}.{suffix}").write_text("contents")
    if fault in {"missing", "linked"}:
        folder.rename(tmp_path / "outside")
        if fault == "linked":
            folder.symlink_to(tmp_path / "outside")
    target = tmp_path / "vm"

    def stage():
        return stage_snapshot_repository(
            source, target, coordinates=platform_coordinates(tmp_path)
        )

    if fault:
        message = {
            "bad-rev": "NANOFAAS_JAVA_ROOT",
            "other-group": "Invalid Java dependency",
            "wrong-cni": "versions differ",
            "linked": "unsupported Maven artifact",
            "missing": "missing Maven artifact",
        }
        with pytest.raises(ValueError, match=message[fault]):
            stage()
    else:
        files = stage()["files"]
        assert len(files) == 6
        assert (
            "io/github/nanofaas/containerd-java/0.26.0/containerd-java-0.26.0.jar"
            in files
        )
        assert not any("containerd-java/0.25.0" in path for path in files)


@pytest.mark.parametrize("folder", ["scripts/containerd", "deploy/containerd-rootless"])
def test_a_source_build_stages_the_versions_its_checkout_names(tmp_path, folder):
    manifest = tmp_path / folder / "dependencies.env"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        "CONTAINERD_JAVA_COORD=io.github.nanofaas:containerd-java:0.26.0\n"
        "CONTAINERD_JAVA_CNI_COORD=io.github.nanofaas:containerd-java-cni:0.26.0\n"
        "LIBCNI_JAVA_COORD=io.github.nanofaas:libcni-java:0.25.0\n"
    )
    assert [version for _, _, version in checkout_coordinates(tmp_path)] == [
        "0.26.0", "0.26.0", "0.25.0",
    ]  # fmt: skip


def test_a_source_build_without_a_manifest_is_refused(tmp_path):
    with pytest.raises(ValueError, match="lacks containerd dependencies"):
        checkout_coordinates(tmp_path)


@pytest.mark.nanofaas
def test_the_pinned_checkout_names_its_containerd_versions(nanofaas_root):
    assert len(checkout_coordinates(nanofaas_root)) == 3
