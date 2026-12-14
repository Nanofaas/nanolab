"""The VM receives only the reviewed snapshot coordinates and a receipt."""

import hashlib
import json
from pathlib import Path

import pytest

from nanolab.config.environment import EnvironmentConfig
from nanolab.tasks.containerd_maven import (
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
    receipt = stage_snapshot_repository(source, target)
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
        stage_snapshot_repository(source, tmp_path / "staged")


def test_stage_snapshot_repository_refuses_a_stage_over_64_mib(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _repository(source)
    jar = source / "io/github/nanofaas/libcni-java/0.24.0/libcni-java-0.24.0.jar"
    with jar.open("wb") as stream:
        stream.truncate(64 * 1024 * 1024)
    with pytest.raises(ValueError, match="exceeds 64 MiB"):
        stage_snapshot_repository(source, tmp_path / "staged")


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


def test_the_readme_names_the_coordinates_staging_accepts() -> None:
    from nanolab.tasks import containerd_maven

    readme = " ".join(
        (Path(__file__).parents[2] / "README.md").read_text(encoding="utf-8").split()
    )
    for _, artifact, version in containerd_maven._COORDINATES:
        assert f"`{artifact}`" in readme
        assert version in readme
    assert (
        "`containerd-java` and `containerd-java-cni` 0.25.0 with `libcni-java` 0.24.0"
        in readme
    )
