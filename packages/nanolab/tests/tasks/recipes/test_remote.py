from __future__ import annotations

import json
import shutil
import subprocess
import tarfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import cast, override

import pytest
from sonata_engine import Resource, Task, TaskInputs, TaskOutcome, Workflow
from sonata_tasks.vm.ports import VmCommandProvider

from nanolab.tasks.recipes.remote import (
    RemoteRecipeRun,
    bundle_recipe_source,
    remote_recipe_distribution_resource,
    remote_recipe_root,
    remote_recipe_run_resource,
)
from nanolab.tasks.resource_tasks import acquire_now, resource_of
from nanolab.tasks.vm.models import VmRequest
from nanolab.workspace.recipe import RecipeRun, prepare_recipe_run
from tests.tasks.recipes.test_workflow import _report, _write_recipe


def test_remote_bundle_retains_source_but_removes_git_remote_and_hooks(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    (source / ".git" / "hooks").mkdir(parents=True)
    (source / ".git" / "objects" / "info").mkdir(parents=True)
    (source / ".git" / "config").write_text(
        '[remote "origin"]\n url = https://secret.example/token\n'
    )
    (source / ".git" / "hooks" / "post-checkout").write_text("secret hook")
    (source / ".git" / "objects" / "info" / "alternates").write_text(
        "/host/private/repo"
    )
    (source / "hello.txt").write_text("tracked edit")
    archive = tmp_path / "source.tar.gz"

    bundle_recipe_source(source, archive)

    with tarfile.open(archive, "r:gz") as bundle:
        names = bundle.getnames()
        assert "source/hello.txt" in names
        assert "source/.git/hooks/post-checkout" not in names
        assert "source/.git/objects/info/alternates" not in names
        config = bundle.extractfile("source/.git/config")
        assert config is not None
        assert b"secret.example" not in config.read()


def test_remote_bundle_preserves_tracked_diff_and_executable_mode(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source with spaces"
    source.mkdir()

    def git(root: Path, *args: str) -> bytes:
        return subprocess.check_output(("git", *args), cwd=root)

    git(source, "init", "-q")
    git(source, "config", "user.email", "test@example.com")
    git(source, "config", "user.name", "Test")
    (source / "old.txt").write_text("remove me")
    (source / "script.sh").write_text("exit 0\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "initial")
    (source / "old.txt").unlink()
    (source / "script.sh").write_text("exit 1\n")
    (source / "script.sh").chmod(0o755)
    recipe = tmp_path / "profile.yaml"
    recipe.write_text("schemaVersion: 2\n")
    staged = prepare_recipe_run(source, recipe, tmp_path / "run", "recipe-123")
    archive = tmp_path / "source.tar.gz"

    bundle_recipe_source(staged.source_dir, archive)
    extracted = tmp_path / "extracted"
    extracted.mkdir()
    with tarfile.open(archive, "r:gz") as bundle:
        bundle.extractall(extracted, filter="data")
    remote = extracted / "source"

    assert git(remote, "rev-parse", "HEAD") == git(source, "rev-parse", "HEAD")
    assert git(remote, "diff", "HEAD", "--binary") == git(
        source, "diff", "HEAD", "--binary"
    )
    assert not (remote / "old.txt").exists()
    assert (remote / "script.sh").stat().st_mode & 0o111


def test_failed_vm_gradle_fetches_log_and_rejects_stale_report(tmp_path: Path) -> None:
    local = RecipeRun(
        tmp_path / "source",
        tmp_path / "recipe.yaml",
        tmp_path / "distribution",
        "recipe-123abc",
    )
    local.output_dir.mkdir()
    (local.output_dir / "distribution.json").write_text('{"stale":true}')
    remote = RemoteRecipeRun(local, PurePosixPath("/home/ubuntu/nanolab-recipe-123abc"))
    resource = resource_of(
        "remote run",
        lambda _inputs: remote,
        lambda _inputs, _value: None,
    )

    class Provider:
        def __init__(self) -> None:
            self.fetched: list[str] = []

        def exec_argv(self, _request, argv, **_kwargs):
            return SimpleNamespace(
                return_code=1 if argv[0] == "sh" else 0,
                stdout="failed",
                stderr="build error",
            )

        def transfer_from(self, _request, *, source, destination):
            self.fetched.append(source)
            destination.write_text("remote log")
            return SimpleNamespace(return_code=0)

    provider = Provider()
    distribution = remote_recipe_distribution_resource(
        run=resource,
        provider=cast(VmCommandProvider, provider),
        request=VmRequest(lifecycle="multipass", name="test"),
        functions=(),
        required_modules=frozenset(),
    )
    inputs = TaskInputs._for_resources({resource: remote}, {resource})

    with pytest.raises(RuntimeError, match="VM command failed"):
        acquire_now(distribution, inputs)
    assert str(remote.root / "gradle.log") in provider.fetched
    assert (local.output_dir.parent / "gradle.log").read_text() == "remote log"


class _LocalVm:
    """A VM whose filesystem is a local directory: its commands really run."""

    def __init__(self, failing: str | None = None) -> None:
        self.failing = failing

    def exec_argv(self, _request, argv, *, remote_dir=None, **_kwargs):
        done = subprocess.run(argv, cwd=remote_dir, capture_output=True, text=True)
        failed = argv[0] == self.failing
        return SimpleNamespace(
            return_code=1 if failed else done.returncode,
            stdout=done.stdout,
            stderr="interrupted" if failed else done.stderr,
        )

    def transfer_to(self, _request, *, source, destination):
        shutil.copyfile(source, destination)
        return SimpleNamespace(return_code=0)

    def transfer_from(self, _request, *, source, destination):
        if not Path(source).is_file():
            return SimpleNamespace(return_code=1, stderr="No such file")
        shutil.copyfile(source, destination)
        return SimpleNamespace(return_code=0)


def _staged(
    tmp_path: Path, vm: _LocalVm, evidence: tuple[tuple[str, Path], ...] = ()
) -> tuple[Resource[RemoteRecipeRun], PurePosixPath, Resource[RecipeRun]]:
    source = tmp_path / "source"
    source.mkdir()
    for argv in (
        ("init", "-q"),
        ("config", "user.email", "test@example.com"),
        ("config", "user.name", "Test"),
    ):
        subprocess.run(("git", *argv), cwd=source, check=True)
    (source / "tracked").write_text("one")
    subprocess.run(("git", "add", "."), cwd=source, check=True)
    subprocess.run(("git", "commit", "-qm", "initial"), cwd=source, check=True)
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("schemaVersion: 2\n")
    local = prepare_recipe_run(source, recipe, tmp_path / "run/recipe", "recipe-abc1")
    run = resource_of("local", lambda _inputs: local, lambda _inputs, _value: None)
    request = VmRequest(lifecycle="multipass", name="test", home=str(tmp_path / "vm"))
    (tmp_path / "vm").mkdir()
    stage = remote_recipe_run_resource(
        run=run,
        provider=cast(VmCommandProvider, vm),
        request=request,
        run_dir=tmp_path / "run/recipe",
        tag="recipe-abc1",
        evidence=evidence,
    )
    return stage, remote_recipe_root(request, "recipe-abc1"), run


def test_a_retry_replaces_what_an_earlier_stage_left(tmp_path: Path) -> None:
    """Reproduced: extraction over an earlier stage kept its extra files."""
    stage, root, run = _staged(tmp_path, _LocalVm())
    Path(root, "source").mkdir(parents=True)
    Path(root, "source/stray").write_text("from an earlier stage")

    _ = acquire_now(
        stage,
        TaskInputs._for_resources({run: acquire_now(run, TaskInputs.empty())}, {run}),
    )

    assert Path(root, "source/tracked").read_text() == "one"
    assert not Path(root, "source/stray").exists()


def test_an_interrupted_extraction_publishes_no_stage(tmp_path: Path) -> None:
    stage, root, run = _staged(tmp_path, _LocalVm(failing="tar"))

    with pytest.raises(RuntimeError, match="interrupted"):
        acquire_now(
            stage,
            TaskInputs._for_resources(
                {run: acquire_now(run, TaskInputs.empty())}, {run}
            ),
        )

    assert not Path(root, "source").exists()


@pytest.mark.parametrize(
    ("failure", "keep", "evidence"),
    [
        (None, False, True),
        ("test failed", False, True),
        ("test failed before k6", False, False),
        ("test failed", True, True),
    ],
)
def test_the_stage_owns_its_evidence_and_its_cleanup(
    tmp_path: Path, failure: str | None, keep: bool, evidence: bool
) -> None:
    """Evidence is fetched on failure too, and the stage survives only `--keep`."""
    local = tmp_path / "k8s-queue-burst.json"
    stage, root, _run = _staged(
        tmp_path, _LocalVm(), evidence=(("k8s-queue-burst.json", local),)
    )

    class Validate(Task[None]):
        title = "Validate"

        @override
        def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
            remote = inputs.resource(stage)
            if evidence:
                Path(remote.root, "k8s-queue-burst.json").write_text("{}")
            if failure:
                raise RuntimeError(failure)
            return TaskOutcome(value=None)

    workflow = Workflow("validate")
    workflow.keep = keep
    workflow.add(Validate(), requires=(stage,))
    if failure:
        with pytest.raises(RuntimeError, match=failure) as raised:
            workflow.run()
        assert "Cleanup errors" not in str(raised.value)
    else:
        workflow.run()

    assert local.is_file() is evidence
    assert Path(root).exists() is keep


def test_a_vm_report_must_name_the_source_its_run_staged(tmp_path: Path) -> None:
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    local = RecipeRun(
        tmp_path / "source", recipe, tmp_path / "distribution", "recipe-123abc"
    )
    local.output_dir.mkdir()
    # The report names revision 123; this run staged 456.
    (tmp_path / "recipe-inputs.json").write_text(
        json.dumps({"revision": "456", "patchSha256": "edits"})
    )
    report = _report(recipe, local.tag, "published")
    remote = RemoteRecipeRun(local, PurePosixPath("/home/ubuntu/nanolab-recipe-123abc"))
    resource = resource_of(
        "remote run", lambda _inputs: remote, lambda _inputs, _value: None
    )

    class Provider:
        def exec_argv(self, _request, _argv, **_kwargs):
            return SimpleNamespace(return_code=0, stdout="", stderr="")

        def transfer_from(self, _request, *, source, destination):
            destination.write_text(
                json.dumps(report) if source.endswith(".json") else "log"
            )
            return SimpleNamespace(return_code=0)

    distribution = remote_recipe_distribution_resource(
        run=resource,
        provider=cast(VmCommandProvider, Provider()),
        request=VmRequest(lifecycle="multipass", name="test"),
        functions=(),
        required_modules=frozenset(),
    )

    with pytest.raises(ValueError, match="source differs"):
        acquire_now(
            distribution, TaskInputs._for_resources({resource: remote}, {resource})
        )
