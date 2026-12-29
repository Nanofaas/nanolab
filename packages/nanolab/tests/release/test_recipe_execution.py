"""Verify source inventory integrity across staging and build outputs."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from nanolab.release import recipe_execution as execution

ROOT = "/home/azureuser/nanofaas-release/v9.9.9"


class LocalProvider:
    """Run transport commands on real files; substitute only the VM root."""

    def __init__(self, root: Path):
        self.root = root

    def path(self, value: str) -> str:
        return value.replace(ROOT, str(self.root))

    def exec_argv(self, request, argv, *, env=None, remote_dir=None, dry_run=False):
        result = subprocess.run(
            tuple(self.path(a) for a in argv),
            cwd=self.path(remote_dir) if remote_dir else None,
            env=os.environ | dict(env or {}),
            text=True,
            capture_output=True,
            check=False,
        )
        return SimpleNamespace(
            return_code=result.returncode, stdout=result.stdout, stderr=result.stderr
        )

    def transfer_to(self, request, *, source, destination):
        shutil.copyfile(source, self.path(destination))
        return SimpleNamespace(return_code=0)

    def transfer_from(self, request, *, source, destination):
        data = Path(self.path(source)).read_bytes()
        Path(destination).write_bytes(data)
        return SimpleNamespace(return_code=0)


@pytest.fixture
def staged(tmp_path):
    source = tmp_path / "vm" / "source"
    source.mkdir(parents=True)
    (source / "build.gradle").write_text("plugins {}\n")
    (source / "settings.gradle").write_text(
        'rootProject.name="probe"\ninclude("project")\n'
    )
    (source / "project").mkdir()
    (source / "project" / "build.gradle").write_text("plugins {}\n")
    (source / "project" / "build").mkdir()
    (source / "project" / "build" / "committed").write_text("guarded\n")
    (source / "link").symlink_to("project/build.gradle")
    inventory = execution.capture_release_inventory(source, tmp_path / "inventory.json")
    return source, inventory


@pytest.mark.parametrize(
    "mutation",
    [
        "bytes",
        "mode",
        "delete",
        "link",
        "escape",
        "ignored",
        "tracked-output",
        "non-project-build",
        "output-link",
    ],
)
def test_archive_inventory_rejects_source_mutation(staged, mutation):
    source, inventory = staged
    if mutation == "bytes":
        (source / "build.gradle").write_text("changed")
    elif mutation == "mode":
        (source / "build.gradle").chmod(0o755)
    elif mutation == "delete":
        (source / "build.gradle").unlink()
    elif mutation in {"link", "escape"}:
        (source / "link").unlink()
        (source / "link").symlink_to(
            "../escape" if mutation == "escape" else "settings.gradle"
        )
    elif mutation == "ignored":
        (source / "ignored-source.java").write_text("added")
    elif mutation == "tracked-output":
        (source / "project/build/committed").write_text("changed")
    elif mutation == "non-project-build":
        (source / "unknown/build").mkdir(parents=True)
        (source / "unknown/build/new").write_text("added")
    else:
        (source / ".gradle").mkdir()
        (source / ".gradle/escape").symlink_to("/etc/passwd")
    with pytest.raises(ValueError, match=r"source|inventory|symlink"):
        execution.verify_release_source(
            inventory_file=inventory,
            provider=LocalProvider(source.parent),
            request=object(),
            source_dir=ROOT + "/source",
        )


def test_inventory_allows_only_source_derived_gradle_outputs(staged):
    source, inventory = staged
    (source / ".gradle/cache").mkdir(parents=True)
    (source / ".gradle/cache/new").write_text("cache")
    (source / "project/build/classes").mkdir()
    (source / "project/build/classes/new").write_text("class")
    execution.verify_release_source(
        inventory_file=inventory,
        provider=LocalProvider(source.parent),
        request=object(),
        source_dir=ROOT + "/source",
    )
    second = execution.capture_release_inventory(
        source, inventory.parent / "second.json"
    )
    assert json.loads(second.read_text())["entries"]["project/build/committed"][
        "sha256"
    ]


def test_inventory_allows_guarded_included_build_cache(staged):
    source, inventory = staged
    (source / "settings.gradle").write_text("includeBuild('plugin')\n")
    (source / "plugin").mkdir()
    (source / "plugin/settings.gradle").write_text('rootProject.name="plugin"\n')
    (source / "plugin/build.gradle").write_text("plugins {}\n")
    execution.capture_release_inventory(source, inventory)
    (source / "plugin/.gradle").mkdir()
    (source / "plugin/.gradle/cache").write_text("output")
    execution.verify_release_source(
        inventory_file=inventory,
        provider=LocalProvider(source.parent),
        request=object(),
        source_dir=ROOT + "/source",
    )


@pytest.mark.parametrize(
    "plugin",
    ["it.unimib.datai.nanofaas.control-plane-modules", "io.github.nanofaas.build"],
)
@pytest.mark.parametrize(
    "module_path", ["async-queue", "k8s-deployment-provider", "deployment-provider/k8s"]
)
def test_inventory_allows_control_plane_module_build_outputs(
    staged, plugin, module_path
):
    source, inventory = staged
    (source / "settings.gradle").write_text(f"plugins {{\n    id '{plugin}'\n}}\n")
    module = source / "platform/modules" / module_path
    module.mkdir(parents=True)
    (module / "module.properties").write_text(f"id={module.name}\n")
    (module / "api").mkdir()
    (module / "api/build.gradle").touch()
    execution.capture_release_inventory(source, inventory)
    (module / "api/build/libs").mkdir(parents=True)
    (module / "build/libs").mkdir(parents=True)
    (module / "build/libs/async-queue.jar").write_text("jar")
    execution.verify_release_source(
        inventory_file=inventory,
        provider=LocalProvider(source.parent),
        request=object(),
        source_dir=ROOT + "/source",
    )


def test_archive_staging_matches_planning_permissions_despite_vm_umask(tmp_path):
    import io
    import tarfile

    from nanolab.release.build import stage_source_archive
    from nanolab.release.model import digest_path

    archive = tmp_path / "source.tar"
    with tarfile.open(archive, "w") as bundle:
        directory = tarfile.TarInfo("project")
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o775
        bundle.addfile(directory)
        file = tarfile.TarInfo("project/build.gradle")
        file.size = 3
        file.mode = 0o664
        bundle.addfile(file, io.BytesIO(b"abc"))
    expected = tmp_path / "expected"
    expected.mkdir()
    with tarfile.open(archive) as bundle:
        bundle.extractall(expected, filter="data")
    (expected / "project").chmod(0o755)
    inventory = execution.capture_release_inventory(
        expected, tmp_path / "inventory.json"
    )
    remote = tmp_path / "vm"
    remote.mkdir()
    provider = LocalProvider(remote)
    stage_source_archive(
        provider,
        object(),
        archive=archive,
        remote_archive=ROOT + "/source.tar",
        remote_source_dir=ROOT + "/source",
        expected_digest=digest_path(archive),
    )
    execution.verify_release_source(
        inventory_file=inventory,
        provider=provider,
        request=object(),
        source_dir=ROOT + "/source",
    )


def test_inventory_rejects_build_outputs_from_undeclared_gradle_project(staged):
    source, inventory = staged
    (source / "foreign").mkdir()
    (source / "foreign/build.gradle").write_text("plugins {}")
    execution.capture_release_inventory(source, inventory)
    (source / "foreign/build").mkdir()
    (source / "foreign/build/source.java").write_text("unexpected source")
    with pytest.raises(ValueError, match="source"):
        execution.verify_release_source(
            inventory_file=inventory,
            provider=LocalProvider(source.parent),
            request=object(),
            source_dir=ROOT + "/source",
        )


def test_inventory_timeout_does_not_publish_partial_evidence(tmp_path, monkeypatch):
    destination = tmp_path / "inventory.json"

    def hung_inventory(argv, **kwargs):
        assert 0 < kwargs.get("timeout", 0) <= 600
        Path(argv[-1]).write_text("partial")
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(execution.subprocess, "run", hung_inventory)
    with pytest.raises(subprocess.TimeoutExpired):
        execution.capture_release_inventory(tmp_path, destination)
    assert not destination.exists()
    assert not destination.with_suffix(".json.partial").exists()
