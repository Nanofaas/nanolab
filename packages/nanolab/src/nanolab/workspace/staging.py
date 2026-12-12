"""Run local builds in a staged copy of the NanoFaaS checkout, never in it.

NanoLab only reads the operator's checkout. Every command the host would run
there -- Gradle, Compose, Helm, Docker build contexts -- runs instead in a
copy staged under the run root: HEAD plus the tracked edits, without untracked
files, the same inputs a recipe stages. Outputs therefore stay under the run.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import replace
from pathlib import Path

from sonata_tasks.execution.models import CommandTaskSpec, TaskResult
from sonata_tasks.execution.ports import CommandTaskExecutor

from nanolab.workspace.recipe import (
    clone_with_edits,
    tracked_state,
    verify_staged_inputs,
)


def stage_checkout(source: Path, destination: Path) -> Path:
    """Stage `source` at `destination`, reusing a stage of the same inputs.

    A stage of the same HEAD and tracked edits is reused with its build
    outputs, so builds stay incremental. One of other inputs is replaced, but
    only when nanolab's record beside it shows that nanolab staged it.
    """
    source = source.resolve()
    destination = destination.absolute()
    if destination.resolve().is_relative_to(source):
        raise ValueError("the stage must be outside the NanoFaaS checkout")
    revision, patch = tracked_state(source)
    identity = {
        "source": str(source),
        "revision": revision,
        "patchSha256": hashlib.sha256(patch).hexdigest(),
    }
    record = destination.with_name(destination.name + ".json")
    if destination.exists() or destination.is_symlink():
        if not record.is_file():
            raise FileExistsError(
                f"refusing to replace {destination}: nanolab did not stage it"
            )
        if json.loads(record.read_text()) == identity:
            try:
                verify_staged_inputs(source, destination)
            except ValueError:
                pass
            else:
                return destination
        shutil.rmtree(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Written first: it is the claim that lets a later run replace a stage
    # this one left half-made.
    record.write_text(json.dumps(identity, indent=2) + "\n")
    clone_with_edits(source, destination, revision, patch)
    return destination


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
