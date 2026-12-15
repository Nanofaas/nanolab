"""Run local builds in a staged copy of the NanoFaaS checkout, never in it.

NanoLab only reads the operator's checkout. Every command the host would run
there -- Gradle, Compose, Helm, Docker build contexts -- runs instead in a
copy staged beside the runs (`runs/staged-source`): HEAD plus the tracked
edits, without untracked files, the same inputs a recipe stages. Outputs
therefore stay there, never in the checkout.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import TextIO

from sonata_tasks.execution.models import CommandTaskSpec, TaskResult
from sonata_tasks.execution.ports import CommandTaskExecutor

from nanolab.workspace.recipe import (
    clone_with_edits,
    tracked_state,
    verify_stage,
)

# Held until the run ends (see `stages_held`), or else until the process exits.
# ponytail: one run per process at a time; a lock per run if runs overlap.
_HELD: dict[Path, TextIO] = {}


@contextmanager
def stages_held() -> Iterator[None]:
    """Free the stages a run staged when the run ends."""
    try:
        yield
    finally:
        while _HELD:
            _HELD.popitem()[1].close()


def stage_checkout(source: Path, destination: Path) -> Path:
    """Stage `source` at `destination`, reusing a stage of the same inputs.

    A stage of the same HEAD and tracked edits is reused with its build
    outputs, so builds stay incremental. One of other inputs is replaced, but
    only when nanolab's record beside it shows that nanolab staged it, and
    only when no other run is using it: each run holds a shared lock on the
    stage for its whole life, and replacing needs the lock alone.
    """
    source = source.resolve()
    destination = destination.absolute()
    if destination.resolve().is_relative_to(source):
        raise ValueError("the stage must be outside the NanoFaaS checkout")
    destination.parent.mkdir(parents=True, exist_ok=True)
    lock = _HELD.get(destination) or destination.with_name(
        destination.name + ".lock"
    ).open("a")
    _HELD[destination] = lock
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        # Another run uses it: wait out any staging, then reuse it or refuse.
        fcntl.flock(lock, fcntl.LOCK_SH)
        if not _matches(source, destination):
            raise RuntimeError(
                f"the stage {destination} is in use by a run of other NanoFaaS "
                "inputs; wait for it to end"
            ) from None
        return destination
    try:
        if not _matches(source, destination):
            _replace(source, destination)
    finally:
        fcntl.flock(lock, fcntl.LOCK_SH)
    return destination


def _identity(source: Path) -> tuple[dict[str, str], str, bytes]:
    revision, patch = tracked_state(source)
    identity = {
        "source": str(source),
        "revision": revision,
        "patchSha256": hashlib.sha256(patch).hexdigest(),
    }
    return identity, revision, patch


def _matches(source: Path, destination: Path) -> bool:
    identity, revision, _patch = _identity(source)
    record = destination.with_name(destination.name + ".json")
    if not (destination.exists() or destination.is_symlink()):
        return False
    if not record.is_file():
        raise FileExistsError(
            f"refusing to replace {destination}: nanolab did not stage it"
        )
    if json.loads(record.read_text()) != identity:
        return False
    try:
        verify_stage(source, destination, revision)
    except ValueError:
        return False
    return True


def _replace(source: Path, destination: Path) -> None:
    identity, revision, patch = _identity(source)
    if destination.exists() or destination.is_symlink():
        shutil.rmtree(destination)
    # Written first: it is the claim that lets a later run replace a stage
    # this one left half-made.
    record = destination.with_name(destination.name + ".json")
    record.write_text(json.dumps(identity, indent=2) + "\n")
    clone_with_edits(source, destination, revision, patch)


class StagedCheckoutExecutor:
    """Send the host's commands for the checkout to its stage instead.

    A command whose working directory is in the checkout, or whose arguments
    name a path in it, runs with those paths moved to the stage, which is
    made on the first such command. Other commands, and dry runs, pass through.
    """

    def __init__(
        self, delegate: CommandTaskExecutor, checkout: Path, stage: Path
    ) -> None:
        """Wrap `delegate`, which runs on the host that has `checkout`."""
        self._delegate = delegate
        self._checkout = checkout.resolve()
        self._stage = stage.absolute()
        self._staged = False
        self._path = re.compile(re.escape(str(self._checkout)) + r"(?=/|$|[\s'\"])")

    def binding_key(self, role: str) -> str:
        """Keep the host's identity: the stage holds the same inputs."""
        return self._delegate.binding_key(role)

    def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
        """Run `task`, in the stage when it would touch the checkout."""
        if not dry_run:
            task = self._redirect(task)
        return self._delegate.run(task, dry_run=dry_run)

    def _redirect(self, task: CommandTaskSpec) -> CommandTaskSpec:
        cwd = task.options.cwd
        inside = cwd is not None and cwd.resolve().is_relative_to(self._checkout)
        stage = str(self._stage)
        argv = tuple(self._path.sub(lambda _match: stage, part) for part in task.argv)
        if not inside and argv == task.argv:
            return task
        if not self._staged:
            stage_checkout(self._checkout, self._stage)
            self._staged = True
        options = task.options
        if cwd is not None and inside:
            moved = self._stage / cwd.resolve().relative_to(self._checkout)
            options = replace(options, cwd=moved)
        return replace(task, argv=argv, options=options)
