"""Commit identity and content checks for staged inputs."""

import hashlib
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class GitState:
    """The commit of the source and whether the worktree is clean."""

    commit: str
    clean: bool


def git_state(repo_root: Path) -> GitState:
    """Return the repository's current commit and whether it has changes."""
    commit = subprocess.run(
        ("git", "rev-parse", "HEAD"),
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    ).stdout.strip()
    status = subprocess.run(
        ("git", "status", "--porcelain=v1"),
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    ).stdout
    return GitState(commit=commit, clean=not status.strip())


def digest_path(path: Path) -> str:
    """Return the `sha256:` digest of a file's contents.

    Reads in 1 MiB blocks so a large source archive never has to be held in
    memory at once.
    """
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return f"sha256:{digest.hexdigest()}"
