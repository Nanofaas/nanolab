"""Host-wide exclusive locks that never wait.

A NanoLab run that would collide with another one on the same machine should
fail at once, naming what is busy, rather than queue behind it or, worse,
proceed and clean up the other run's state. `flock` is released by the kernel
when the process exits, so a crashed run never leaves the lock held.
"""

from __future__ import annotations

import fcntl
import os
import stat
from pathlib import Path
from tempfile import gettempdir


def lock_path(namespace: str, name: str) -> Path:
    """Name a per-user lock file under the temporary directory."""
    return Path(gettempdir()) / f"{namespace}-{os.getuid()}" / f"{name}.lock"


def try_lock(path: Path) -> int | None:
    """Take an exclusive lock on `path`; None when another process holds it."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(
        path,
        os.O_CREAT
        | os.O_RDWR
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        os.close(descriptor)
        raise RuntimeError(f"unsafe lock file {path}")
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        return None
    return descriptor


def unlock(descriptor: int) -> None:
    """Give back a lock `try_lock` took."""
    try:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)
