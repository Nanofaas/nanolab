"""Resource factory for a registered nanoFaaS function."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, Protocol

from sonata_engine import Resource, TaskInputs
from sonata_tasks.command import CommandTask
from sonata_tasks.compensation import best_effort

from nanolab.tasks.manifest import FunctionManifest
from nanolab.tasks.resource_tasks import resource_of

type Ownership = Literal["created", "borrowed"]


class RegistrationRefusedError(RuntimeError):
    """Raised before this run registered anything: there is nothing to undo."""


def require_same_registration(
    title: str, manifest: FunctionManifest, response: object
) -> None:
    """Refuse unless an existing registration is the function `manifest` describes.

    Only the fields the manifest itself controls: enough to tell "this is the
    function we were about to register, already there" from "something else is
    using this name," without demanding the deployment-derived fields
    (`deploymentBackend`, `endpointUrl`) that can legitimately differ after a
    reconcile.
    """
    if not (
        isinstance(response, dict)
        and response.get("name") == manifest.name
        and response.get("image") == manifest.image
        and response.get("requestedExecutionMode") == manifest.execution_mode
    ):
        raise RegistrationRefusedError(
            f"{title}: {manifest.name} is already registered with a different manifest"
        )


class Registration(Protocol):
    """A register that reports whether this run created the function."""

    title: str

    def register(self, inputs: TaskInputs) -> Ownership:
        """Register the function, or find this same manifest already there.

        Raise `RegistrationRefusedError` when nothing was registered (the name is
        held by another manifest, or the lookup itself failed), and any other
        error when the attempt may have left a registration behind.
        """
        ...


def function_resource(
    *,
    name: str,
    register: Registration,
    delete: CommandTask,
    readiness: tuple[CommandTask, ...] = (),
    requires: tuple[Resource[Any], ...] = (),
    always_release: bool = True,
    ledger: Path | None = None,
) -> Resource[Ownership]:
    """Build a registered nanoFaaS function as an acquire/release pair.

    The commands are injected because every workflow registers differently — the
    CLI applies a manifest through its own binary, others POST with curl — while
    the ownership around them is shared here.

    The acquired value records whose function it is. `created` is this run's:
    a failed readiness compensates it and release deletes it. `borrowed` was
    already registered with this manifest — restored by the control plane's
    catalog after a restart, or left by someone else — and is never deleted.
    A refused registration made nothing, so nothing is compensated: deleting
    there would remove a function another manifest owns.

    `always_release` is True for the same reason `managed_process_resource` sets
    it: a function still registered after the run is not something `--keep` was
    asked for. `--keep` means keep the VM and the platform on it, both
    expensive to rebuild; re-registering a function costs a second.

    `requires` is a real compiled edge (e.g. the Helm release whose control plane
    the function is registered against), not merely something every consumer also
    happens to list: a slice that keeps this function keeps its dependencies too.

    A run that resumes passes `ledger`, a directory of its own, as
    `provisioned_vm` does for VMs: a marker named after the function is written
    before the register and removed after the delete. A crashed attempt leaves
    its function registered and its marker behind, so the rerun that finds the
    same manifest there knows it is its own, not borrowed.
    """
    title = f"Acquire {name}"
    marker = ledger / name if ledger is not None else None

    def acquire(inputs: TaskInputs) -> Ownership:
        ownership: Ownership | None = None
        owned = marker is not None and marker.is_file()
        if marker is not None:
            # ponytail: a compensated acquire leaves the marker; it only ever
            # claims a function of this name for this run.
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
        try:
            ownership = register.register(inputs)
            if ownership == "borrowed" and owned:
                ownership = "created"
            elif ownership == "borrowed" and marker is not None:
                marker.unlink(missing_ok=True)
            for check in readiness:
                _ = check.run(inputs)
        except RegistrationRefusedError:
            # Refused means nothing was registered: claim nothing for a resume.
            if marker is not None and not owned:
                marker.unlink(missing_ok=True)
            raise
        except BaseException as error:
            if ownership != "borrowed":
                best_effort(
                    error,
                    lambda: delete.run(inputs),
                    what=f"compensation for {title}",
                )
            raise
        return ownership

    def release(inputs: TaskInputs, ownership: Ownership | None) -> None:
        # None is a journal written before ownership was recorded; those
        # releases always deleted.
        if ownership != "borrowed":
            _ = delete.run(inputs)
        if marker is not None:
            marker.unlink(missing_ok=True)

    return resource_of(
        title,
        acquire,
        release,
        requires=requires,
        always_release=always_release,
    )
