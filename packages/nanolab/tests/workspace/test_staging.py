"""Builds run in a staged copy of the checkout, which nanolab only reads."""

from __future__ import annotations

import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from sonata_tasks.execution.models import CommandOptions, CommandTaskSpec, TaskResult
from sonata_tasks.execution.ports import CommandTaskExecutor
from sonata_tasks.shell import SubprocessShell
from sonata_tasks.tasks.executors import HostCommandTaskExecutor

from nanolab.workspace.staging import StagedCheckoutExecutor, stage_checkout


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def _checkout(tmp_path: Path) -> Path:
    source = tmp_path / "nanofaas"
    source.mkdir()
    _git(source, "init", "-q")
    _git(source, "config", "user.email", "test@example.com")
    _git(source, "config", "user.name", "Test")
    (source / "tracked").write_text("committed")
    _git(source, "add", ".")
    _git(source, "commit", "-qm", "initial")
    (source / "tracked").write_text("edited")
    (source / "untracked").write_text("local only")
    return source


def test_the_stage_holds_head_and_tracked_edits_only(tmp_path: Path) -> None:
    source = _checkout(tmp_path)
    before = _git(source, "status", "--porcelain")

    stage = stage_checkout(source, tmp_path / "run/staged-source")

    assert (stage / "tracked").read_text() == "edited"
    assert not (stage / "untracked").exists()
    assert _git(stage, "rev-parse", "HEAD") == _git(source, "rev-parse", "HEAD")
    assert _git(source, "status", "--porcelain") == before


def test_unchanged_inputs_reuse_the_stage_and_its_build_outputs(
    tmp_path: Path,
) -> None:
    source = _checkout(tmp_path)
    stage = stage_checkout(source, tmp_path / "run/staged-source")
    (stage / "build").mkdir()

    again = stage_checkout(source, tmp_path / "run/staged-source")

    assert again == stage
    assert (stage / "build").is_dir()


def test_changed_inputs_replace_the_stage(tmp_path: Path) -> None:
    source = _checkout(tmp_path)
    stage = stage_checkout(source, tmp_path / "run/staged-source")
    (stage / "build").mkdir()
    (source / "tracked").write_text("edited again")

    stage_checkout(source, tmp_path / "run/staged-source")

    assert (stage / "tracked").read_text() == "edited again"
    assert not (stage / "build").exists()


def test_a_directory_nanolab_did_not_stage_is_left_alone(tmp_path: Path) -> None:
    source = _checkout(tmp_path)
    foreign = tmp_path / "run/staged-source"
    foreign.mkdir(parents=True)
    (foreign / "keep").write_text("operator data")

    with pytest.raises(FileExistsError):
        stage_checkout(source, foreign)

    assert (foreign / "keep").read_text() == "operator data"


def test_a_stage_in_use_is_never_replaced_under_its_run(tmp_path: Path) -> None:
    """Refuse other inputs while another run uses the stage, and keep it.

    Reproduced: a second run with other inputs deleted the shared stage while
    the first was still building in it.
    """
    import fcntl

    source = _checkout(tmp_path)
    stage = stage_checkout(source, tmp_path / "runs/staged-source")
    (stage / "build").mkdir()
    in_use = (tmp_path / "runs/staged-source.lock").open("a")
    fcntl.flock(in_use, fcntl.LOCK_SH)
    (source / "tracked").write_text("edited again")

    with pytest.raises(RuntimeError, match="in use"):
        stage_checkout(source, tmp_path / "runs/staged-source")

    assert (stage / "build").is_dir()
    assert (stage / "tracked").read_text() == "edited"
    in_use.close()


@dataclass
class _Recording:
    seen: list[CommandTaskSpec] = field(default_factory=list)

    def binding_key(self, role: str) -> str:
        return f"test:{role}"

    def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
        self.seen.append(task)
        return TaskResult(task_id=task.task_id, status="passed", return_code=0)


def _spec(argv: tuple[str, ...], cwd: Path | None) -> CommandTaskSpec:
    return CommandTaskSpec("t", "t", argv, options=CommandOptions(cwd=cwd))


def test_commands_for_the_checkout_run_in_the_stage(tmp_path: Path) -> None:
    source = _checkout(tmp_path)
    stage = tmp_path / "run/staged-source"
    delegate = _Recording()
    executor: CommandTaskExecutor = StagedCheckoutExecutor(delegate, source, stage)

    executor.run(
        _spec(
            ("sh", "-c", f"cd {source}/cli && rsync {source}/./x/ {source}-other/"),
            source / "cli",
        )
    )

    (task,) = delegate.seen
    assert task.options.cwd == stage / "cli"
    assert task.argv[2] == f"cd {stage}/cli && rsync {stage}/./x/ {source}-other/"
    assert (stage / "tracked").read_text() == "edited"
    assert executor.binding_key("host") == "test:host"


def test_other_commands_and_dry_runs_neither_stage_nor_change(tmp_path: Path) -> None:
    source = _checkout(tmp_path)
    stage = tmp_path / "run/staged-source"
    delegate = _Recording()
    executor = StagedCheckoutExecutor(delegate, source, stage)
    elsewhere = _spec(("docker", "ps"), tmp_path)
    planned = _spec(("./gradlew", "build"), source)

    executor.run(elsewhere)
    executor.run(planned, dry_run=True)

    assert delegate.seen == [elsewhere, planned]
    assert not stage.exists()


def test_a_build_succeeds_against_a_read_only_checkout(tmp_path: Path) -> None:
    """The build's outputs land under the run root; the checkout is not written."""
    source = _checkout(tmp_path)
    run_root = tmp_path / "run"
    executor = StagedCheckoutExecutor(
        HostCommandTaskExecutor(SubprocessShell()), source, run_root / "staged-source"
    )
    writable = [source, *source.rglob("*")]
    for path in writable:
        path.chmod(path.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    try:
        result = executor.run(
            _spec(("sh", "-c", "mkdir -p build && echo jar > build/out"), source)
        )
    finally:
        for path in writable:
            path.chmod(path.stat().st_mode | stat.S_IWUSR)

    assert result.return_code == 0, result.stderr
    assert (run_root / "staged-source/build/out").read_text() == "jar\n"
    assert not (source / "build").exists()
