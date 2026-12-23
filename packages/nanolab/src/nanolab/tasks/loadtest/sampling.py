"""Ownership at the start/stop adapter boundary of a measured load task.

Sonata owns the surrounding workflow resources. These adapters also run directly
from Python; they must unwind partial thread startup before returning an error
to that owner. They do not execute tasks, choose steps or maintain a journal.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Protocol


class Sampling(Protocol):
    """Something that samples for as long as the load runs.

    All the load task does is bracket the run, so this is all it should have to
    be given — asking for the reading too would exclude a sampler that only
    records elsewhere.
    """

    def start(self) -> None:
        """Start sampling for the load run."""
        ...

    def stop(self) -> None:
        """Stop sampling once the load run is over."""
        ...


def _cleanup(
    actions: Sequence[Callable[[], None]], primary: BaseException | None = None
) -> None:
    """Attempt every cleanup, retaining the primary failure and secondary notes."""
    failure = primary
    for action in actions:
        try:
            action()
        except BaseException as error:
            if failure is None:
                failure = error
            elif error is not failure:
                failure.add_note(f"Sampler cleanup failed: {error!r}")
                for note in getattr(error, "__notes__", ()):
                    failure.add_note(note)
    if primary is None and failure is not None:
        raise failure


def start_sampling_thread(
    *, target: Callable[[], None], stop: threading.Event, name: str
) -> threading.Thread:
    """Admit resource access only after launch succeeds.

    An unpublished native worker may briefly outlive a failed launch, but its
    closed admission decision prevents target access even after a restart.
    """
    decided = threading.Event()
    admitted = False

    def run() -> None:
        decided.wait()
        if admitted:
            target()

    thread = threading.Thread(target=run, name=name, daemon=True)
    try:
        thread.start()
        admitted = True
        decided.set()
    except BaseException as error:
        admitted = False
        stop.set()
        decided.set()
        if thread.ident is not None:
            _cleanup((thread.join,), error)
        raise
    return thread


class SamplingGroup:
    """Bracket only successfully started samplers, releasing in reverse order."""

    def __init__(
        self,
        samplers: Sequence[Sampling],
        *,
        after_stop: Callable[[], None] | None = None,
    ) -> None:
        """Keep the samplers and optional evidence writer for their owned lifetime."""
        self._samplers = tuple(samplers)
        self._after_stop = after_stop
        self._owned: list[Sampling] = []
        self._active = False

    def start(self) -> None:
        """Start in order; a failing sampler must compensate its own partial start."""
        if self._active:
            raise RuntimeError("Sampling group already started")
        self._active = True
        try:
            for sampler in self._samplers:
                sampler.start()
                self._owned.append(sampler)
        except BaseException as error:
            self._stop(error)
            raise

    def stop(self) -> None:
        """Release every owned sampler once, then retain the collected evidence."""
        self._stop()

    def _stop(self, primary: BaseException | None = None) -> None:
        owned, self._owned = self._owned, []
        self._active = False
        actions = [sampler.stop for sampler in reversed(owned)]
        if owned and self._after_stop is not None:
            actions.append(self._after_stop)
        _cleanup(actions, primary)


@contextmanager
def sample_during(sampler: Sampling) -> Iterator[None]:
    """Sample around a direct task call without hiding its failure during cleanup."""
    sampler.start()
    try:
        yield
    except BaseException as error:
        _cleanup((sampler.stop,), error)
        raise
    else:
        sampler.stop()
