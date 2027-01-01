"""Checked VM commands and file transfers for NanoLab workflows."""

import hashlib
from pathlib import Path, PurePosixPath

from sonata_tasks.vm.ports import VmCommandProvider

from nanolab.tasks.vm.models import VmRequest


def remote_command(
    provider: VmCommandProvider,
    request: VmRequest,
    argv: tuple[str, ...],
    *,
    remote_dir: str | None = None,
) -> str:
    """Execute one VM command and fail closed on unsuccessful execution."""
    result = provider.exec_argv(
        request, argv, env=None, remote_dir=remote_dir, dry_run=False
    )
    if result.return_code:
        raise RuntimeError(f"VM command failed: {argv[0]}: {result.stderr}")
    return result.stdout


def transfer_to(
    provider: VmCommandProvider,
    request: VmRequest,
    local: Path,
    remote: PurePosixPath,
) -> None:
    """Upload `local` to `remote` and require the copy to hash the same."""
    result = provider.transfer_to(request, source=local, destination=str(remote))
    if result.return_code:
        raise RuntimeError(f"VM transfer failed: {remote}")
    with local.open("rb") as stream:
        expected = hashlib.file_digest(stream, "sha256").hexdigest()
    actual = remote_command(provider, request, ("sha256sum", str(remote))).split()
    if not actual or actual[0] != expected:
        raise ValueError(f"Transferred file differs from its source: {remote}")


def transfer_from(
    provider: VmCommandProvider,
    request: VmRequest,
    remote: PurePosixPath,
    local: Path,
) -> None:
    """Download `remote` to `local`, failing closed."""
    local.parent.mkdir(parents=True, exist_ok=True)
    result = provider.transfer_from(request, source=str(remote), destination=local)
    if result.return_code:
        raise RuntimeError(f"VM transfer failed: {remote}")
