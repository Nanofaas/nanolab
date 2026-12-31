"""Attach bounded startup diagnostics to Sonata-managed control planes."""

import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from threading import Event, Thread

from sonata_engine import Resource, TaskInputs
from sonata_tasks.process import managed_process_resource

from nanolab.tasks.resource_tasks import acquire_now, release_now, resource_of

_TAIL_BYTES = 4096
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_SENSITIVE = re.compile(
    r"password|passwd|secret|token|authorization|cookie|credential|bearer|"
    r"api[-_ ]?key|private[-_ ]?key|://|=",
    re.IGNORECASE,
)


class _StartupOutput:
    """Drain for the child's lifetime, retaining only the end of startup."""

    def __init__(self) -> None:
        self._tail = b""
        self._ready = Event()
        self._reader: Thread | None = None

    def _drain(self, fd: int) -> None:
        with os.fdopen(fd, "rb", buffering=0) as stream:
            while chunk := stream.read(_TAIL_BYTES):
                if not self._ready.is_set():
                    self._tail = (self._tail + chunk)[-_TAIL_BYTES:]

    def spawn(
        self, argv: tuple[str, ...], *, cwd: Path, **_options: object
    ) -> subprocess.Popen[bytes]:
        # Start the reader first so even a thread failure cannot orphan a child.
        read_fd, write_fd = os.pipe()
        with os.fdopen(write_fd, "wb") as writer:
            reader = Thread(target=self._drain, args=(read_fd,), daemon=True)
            try:
                reader.start()
            except BaseException:
                os.close(read_fd)
                raise
            self._reader = reader
            # Checkout paths belong to NanoLab. Rust validates every
            # NANOFAAS_* variable as a server configuration key.
            env = os.environ.copy()
            env.pop("NANOFAAS_ROOT", None)
            for role in ("JAVA", "RUST", "FUNCTIONS", "SDKS", "PLATFORM"):
                env.pop(f"NANOFAAS_{role}_ROOT", None)
            return subprocess.Popen(
                argv, cwd=cwd, env=env, stdout=writer, stderr=subprocess.STDOUT
            )

    def ready(self) -> None:
        self._ready.set()
        self._tail = b""

    def diagnostic(self) -> str:
        # Sonata has already stopped the child. An inherited descriptor in
        # a grandchild must never hold up compensation indefinitely.
        if self._reader is None:
            return ""
        self._reader.join(timeout=1)
        tail = self._tail
        if len(tail) == _TAIL_BYTES:
            tail = tail.partition(b"\n")[2]  # drop a potentially partial secret
        lines = _ANSI.sub("", tail.decode(errors="replace")).splitlines()
        return " | ".join(
            line.strip()
            for line in lines
            if line.strip() and line.isprintable() and not _SENSITIVE.search(line)
        )[-1024:]


type _Process = subprocess.Popen[bytes]
type _Owned = tuple[Resource[_Process], _Process]


def control_plane_process(
    *, title: str, argv: tuple[str, ...], cwd: Path, ready: Callable[[], bool]
) -> Resource[_Owned]:
    """Let Sonata own readiness, compensation and release for each acquisition."""

    def acquire(inputs: TaskInputs) -> _Owned:
        output = _StartupOutput()
        resource = managed_process_resource(
            title=title, argv=argv, cwd=cwd, ready=ready, spawn=output.spawn
        )
        try:
            process = acquire_now(resource, inputs)
        except RuntimeError as error:
            if detail := output.diagnostic():
                raise RuntimeError(f"{error} — {detail}") from error
            raise
        output.ready()
        return resource, process

    def release(inputs: TaskInputs, owned: _Owned) -> None:
        resource, process = owned
        release_now(resource, inputs, process)

    return resource_of(title, acquire, release, always_release=True)
