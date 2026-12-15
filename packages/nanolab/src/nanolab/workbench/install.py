"""Install the pinned nanofaas.workbench collection into the workspace."""

from __future__ import annotations

import errno
import json
import re
import socket
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any, override

import yaml
from sonata_engine import Resource, Task, TaskInputs, TaskOutcome

from nanolab.tasks.infra.ansible import bundled_ansible_root, workbench_collections_path
from nanolab.tasks.resource_tasks import release_call

_REQUIREMENTS = "requirements.yml"
# The supervisor image of the pinned release, by digest (its release notes
# give it): the collection names it by a tag only. Moves with requirements.yml.
SUPERVISOR_IMAGE = (
    "ghcr.io/nanofaas/workbench-supervisor:0.4.1"
    "@sha256:38577a490b6dc473c3ba067bd34ea75ea9affb2d0bc69fa8a1fac7c7a64ffb37"
)
# Written after an install: the commit it installed, which MANIFEST.json's
# version cannot tell apart from another commit of the same version.
_MARKER = ".nanolab-workbench-ref"


def _pinned_ref() -> str:
    data: dict[str, Any] = yaml.safe_load(
        (bundled_ansible_root() / _REQUIREMENTS).read_text()
    )
    return str(data["collections"][0]["version"])


def _installed(collections: Path) -> bool:
    manifest = collections / "ansible_collections/nanofaas/workbench/MANIFEST.json"
    return manifest.is_file()


def _installed_ref(collections: Path) -> str | None:
    try:
        return (collections / _MARKER).read_text().strip()
    except OSError:
        return None


def record_collection(path: Path) -> None:
    """Record in a run which workbench it used."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"ref": _pinned_ref(), "supervisorImage": SUPERVISOR_IMAGE}) + "\n"
    )


def ensure_installed() -> Path:
    """Install the pinned collection unless it is already there; return its path."""
    collections = workbench_collections_path()
    if _installed(collections) and _installed_ref(collections) == _pinned_ref():
        return collections
    _ansible_python()  # galaxy on the wrong ansible fails less legibly
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "ansible.cli.galaxy",
            "collection",
            "install",
            "--force",
            "-r",
            str(bundled_ansible_root() / _REQUIREMENTS),
            "-p",
            str(collections),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    # galaxy exits 0 when no candidate fits (a requires_ansible conflict).
    if done.returncode != 0 or not _installed(collections):
        raise RuntimeError(
            f"installing the workbench collection failed: "
            f"{(done.stderr or done.stdout).strip()[-500:]}"
        )
    (collections / _MARKER).write_text(_pinned_ref())
    return collections


ANSIBLE_CORE = "2.20"


def _run(*argv: str) -> subprocess.CompletedProcess[str]:
    """Run a check; a missing or hung program fails it like a non-zero exit."""
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, check=False, timeout=60
        )
    except (OSError, subprocess.SubprocessError) as error:
        return subprocess.CompletedProcess(argv, 127, "", str(error))


def _ansible_python() -> str:
    """Check the Ansible installed with NanoLab, independent of PATH."""
    version = _run(sys.executable, "-m", "ansible.cli.adhoc", "--version").stdout
    core = re.search(r"core (\d+\.\d+)\.", version)
    if core is None or core[1] != ANSIBLE_CORE:
        raise RuntimeError(
            f"the workbench needs ansible-core {ANSIBLE_CORE}.x in {sys.executable}; "
            f"Ansible reports: {version.strip()[:200] or 'nothing'}"
        )
    return sys.executable


def check_operator(ports: Iterable[tuple[str, int]]) -> None:
    """Refuse a run the operator host cannot hold, before anything deploys.

    ansible-core 2.20 in NanoLab's Python with `requests` (the
    community.docker modules need it), a reachable Docker, and every
    operator-side port (`(address, port)`) still free.
    """
    python = _ansible_python()
    if _run(python, "-c", "import requests").returncode:
        raise RuntimeError(
            f"ansible's Python ({python}) cannot import requests, which "
            "community.docker needs: install it there"
        )
    if (docker := _run("docker", "info")).returncode:
        raise RuntimeError(f"docker info failed: {docker.stderr.strip()[:200]}")
    for address, port in ports:
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((address, port))
            except OSError as error:
                # Only "in use": an address not up yet is the deploy's to report.
                if error.errno != errno.EADDRINUSE:
                    continue
                raise RuntimeError(
                    f"{address}:{port} is already bound on the operator "
                    f"(an earlier run still up?): {error}"
                ) from error


class InstallWorkbench(Task[Path]):
    """`ansible-galaxy collection install` the pin, unless it is already there."""

    title = "Install the workbench collection"
    idempotent = True

    @override
    def run(self, inputs: TaskInputs) -> TaskOutcome[Path]:
        del inputs
        return TaskOutcome(value=ensure_installed())


class OperatorPreflight(InstallWorkbench):
    """Check tools and install collections before acquiring experiment VMs."""

    title = "Prepare the experiment operator"
    idempotent = False

    def __init__(self, ports: Iterable[tuple[str, int]] = ()) -> None:
        """Keep the platform ports to check before infrastructure acquisition."""
        self.ports = tuple(ports)

    @override
    def run(self, inputs: TaskInputs) -> TaskOutcome[Path]:
        check_operator(self.ports)
        return super().run(inputs)


def workbench_resource() -> Resource[Path]:
    """Return the resource members require for the installed collections path."""
    return Resource(
        "Install the workbench collection",
        InstallWorkbench(),
        release_call("Release the workbench collection", lambda _i, _v: None),
    )
