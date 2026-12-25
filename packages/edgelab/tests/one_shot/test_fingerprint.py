"""An experiment is identified by the code and the versions it runs."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgelab.config.inputs import load_environment, load_scenario
from edgelab.plans import build_workflow
from edgelab.tasks import artifacts

PACKAGES = {
    "nanolab": "nanolab",
    "sonata-engine": "sonata_engine",
    "sonata-tasks": "sonata_tasks",
}


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """Every package installed from an index; tests change one thing at a time."""
    metadata = {
        name: SimpleNamespace(version="1.0", read_text=lambda _: None)
        for name in PACKAGES
    }
    for module in ("edgelab", *PACKAGES.values()):
        (tmp_path / module).mkdir()
        (tmp_path / module / "code.py").write_text("original")
    (tmp_path / "edgelab/requirements.yml").write_text("version: abc")
    monkeypatch.setattr(artifacts, "files", lambda name: tmp_path / name)
    monkeypatch.setattr(artifacts, "distribution", metadata.__getitem__)
    return tmp_path, metadata


def from_url(metadata, name, **origin):
    document = json.dumps({"url": "file:///somewhere"} | origin)
    metadata[name].read_text = lambda _: document


@pytest.mark.parametrize("file", ["code.py", "requirements.yml"])
def test_every_file_of_edgelab_changes_the_fingerprint(installed, file):
    """The workbench commit and the supervisor image are written in them."""
    root, _ = installed
    before = artifacts.package_fingerprint()
    (root / "edgelab" / file).write_text("changed")
    assert artifacts.package_fingerprint() != before


@pytest.mark.parametrize("name", PACKAGES)
def test_every_version_it_runs_on_changes_the_fingerprint(installed, name):
    _, metadata = installed
    before = artifacts.package_fingerprint()
    metadata[name].version = "1.1"
    assert artifacts.package_fingerprint() != before


def test_files_count_only_where_a_version_does_not_fix_them(installed):
    root, metadata = installed
    before = artifacts.package_fingerprint()
    (root / "nanolab/code.py").write_text("changed")
    assert artifacts.package_fingerprint() == before
    from_url(metadata, "nanolab", archive_info={})
    built = artifacts.package_fingerprint()
    (root / "nanolab/code.py").write_text("changed again")
    assert artifacts.package_fingerprint() != built
    assert artifacts.fingerprint_document()["development"] is False


@pytest.mark.parametrize("name", PACKAGES)
def test_an_editable_package_is_development(installed, name):
    _, metadata = installed
    assert artifacts.fingerprint_document()["development"] is False
    from_url(metadata, name, dir_info={"editable": True})
    assert artifacts.fingerprint_document()["development"] is True


def test_a_qualification_from_development_stops_before_any_machine(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "edgelab.plans.qualification.build_one_shot_qualification_plan",
        lambda *_a, **_k: "plan",
    )
    scenario = load_scenario(Path("one-shot-qualification.yaml"))
    environment = load_environment(Path("multipass-one-shot.yaml.example"))

    def build(development, run_dir):
        monkeypatch.setattr(
            "edgelab.plans.fingerprint_document", lambda: {"development": development}
        )
        return build_workflow(scenario, environment, root=tmp_path, run_dir=run_dir)

    assert build(False, tmp_path / "run") == "plan"
    with pytest.raises(ValueError, match="development"):
        build(True, tmp_path / "run")


@pytest.mark.parametrize("stage", ["calibration", "qualification", "pilot"])
def test_a_development_installation_refuses_what_only_wheels_can_use(
    stage, tmp_path, monkeypatch
):
    """Its scientific calibration would be useless to the wheels, hours later."""
    monkeypatch.setattr(
        "edgelab.plans.fingerprint_document", lambda: {"development": True}
    )
    scenario = load_scenario(Path(f"one-shot-multifunction-{stage}.yaml"))
    environment = load_environment(Path("multipass-one-shot.yaml.example"))
    with pytest.raises(ValueError, match="install the built wheels"):
        build_workflow(scenario, environment, root=tmp_path, run_dir=tmp_path / "run")
    assert not (tmp_path / "run").exists()


def test_a_refused_artifact_may_come_from_another_installation():
    assert "editable" in artifacts.OTHER_IMPLEMENTATION


def test_this_checkout_is_development_and_says_what_it_ran():
    document = artifacts.fingerprint_document()
    assert document["development"] is True
    assert set(document) == {"edgelabFiles", *PACKAGES, "development"}
