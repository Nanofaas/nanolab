"""Check catalog staging without provisioning a VM."""

from types import SimpleNamespace

import pytest

from nanolab.application.provisioning import _catalog_operations
from nanolab.functions.catalog import remote_catalog_command


def test_vm_paths_only_rebase_catalog_arguments(tmp_path, monkeypatch):
    catalog = tmp_path / "source with spaces"
    catalog.mkdir()
    (catalog / "catalog.yaml").touch()
    monkeypatch.setenv("NANOFAAS_FUNCTIONS_ROOT", str(catalog))
    project = catalog / "functions/word-stats/java"
    args = (str(project / "gradlew"), "-p", str(project), "bootJar")
    translated = remote_catalog_command(args)
    assert translated[4:] == (
        "./functions/word-stats/java/gradlew",
        "-p",
        "./functions/word-stats/java",
        "bootJar",
    )
    other = (str(catalog) + "-other/gradlew", ":control-plane:bootJar")
    assert remote_catalog_command(other) == other


def test_vm_catalog_requires_clean_source_and_separates_sdk(tmp_path, monkeypatch):
    (tmp_path / "catalog.yaml").touch()
    monkeypatch.setenv("NANOFAAS_FUNCTIONS_ROOT", str(tmp_path))
    scenario = SimpleNamespace(workflow="loadtest", recipe_profile=None)
    state = {"status": b"M catalog.yaml", "rev-parse": b"1" * 40}
    monkeypatch.setattr(
        "nanolab.application.provisioning.git_output",
        lambda root, command, *args: state[command],
    )
    with pytest.raises(ValueError, match="clean functions"):
        _catalog_operations(scenario)  # pyright: ignore[reportArgumentType]
    state["status"] = b""
    for loadgen in (True, False):
        (operation,) = _catalog_operations(scenario, loadgen=loadgen)  # pyright: ignore[reportArgumentType]
        assert operation.execution_target == "vm"
        assert operation.argv[-1] == "1" * 40
        assert ("submodule update" in operation.argv[2]) is not loadgen
        assert str(tmp_path) not in str(operation.argv)
