"""Verify source inventory integrity across staging and build outputs."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from nanolab.tasks.recipes import inventory as execution


def verify(source, inventory):
    after = execution.capture_source_inventory(source, inventory.parent / "after.json")
    execution.verify_source_inventory(
        json.loads(inventory.read_text()), json.loads(after.read_text()), source
    )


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
    inventory = execution.capture_source_inventory(source, tmp_path / "inventory.json")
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
        verify(source, inventory)


def test_inventory_allows_only_source_derived_gradle_outputs(staged):
    source, inventory = staged
    (source / ".gradle/cache").mkdir(parents=True)
    (source / ".gradle/cache/new").write_text("cache")
    (source / "project/build/classes").mkdir()
    (source / "project/build/classes/new").write_text("class")
    verify(source, inventory)
    second = execution.capture_source_inventory(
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
    execution.capture_source_inventory(source, inventory)
    (source / "plugin/.gradle").mkdir()
    (source / "plugin/.gradle/cache").write_text("output")
    verify(source, inventory)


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
    execution.capture_source_inventory(source, inventory)
    (module / "api/build/libs").mkdir(parents=True)
    (module / "build/libs").mkdir(parents=True)
    (module / "build/libs/async-queue.jar").write_text("jar")
    verify(source, inventory)


def test_inventory_rejects_build_outputs_from_undeclared_gradle_project(staged):
    source, inventory = staged
    (source / "foreign").mkdir()
    (source / "foreign/build.gradle").write_text("plugins {}")
    execution.capture_source_inventory(source, inventory)
    (source / "foreign/build").mkdir()
    (source / "foreign/build/source.java").write_text("unexpected source")
    with pytest.raises(ValueError, match="source"):
        verify(source, inventory)


def test_inventory_timeout_does_not_publish_partial_evidence(tmp_path, monkeypatch):
    destination = tmp_path / "inventory.json"

    def hung_inventory(argv, **kwargs):
        assert 0 < kwargs.get("timeout", 0) <= 600
        Path(argv[-1]).write_text("partial")
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(execution.subprocess, "run", hung_inventory)
    with pytest.raises(subprocess.TimeoutExpired):
        execution.capture_source_inventory(tmp_path, destination)
    assert not destination.exists()
    assert not destination.with_suffix(".json.partial").exists()
