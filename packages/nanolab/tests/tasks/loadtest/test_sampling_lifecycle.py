"""Characterize ownership and error precedence at the existing sampler adapters."""

import asyncio
from pathlib import Path
from typing import cast

import pytest
from sonata_engine import TaskInputs

from nanolab.tasks.loadtest import RunK6Task
from nanolab.tasks.loadtest.concurrency import (
    ConcurrencyWatcher,
    ConcurrencyWatcherGroup,
)
from nanolab.tasks.loadtest.resources import ResourceWatcher, ResourceWatcherGroup
from tests.tasks.loadtest.test_workflow import FakeRunK6


class Sampler:
    def __init__(self, name, events, *, start_error=None, stop_error=None):
        self.name = name
        self.events = events
        self.start_error = start_error
        self.stop_error = stop_error

    def start(self):
        self.events.append(f"start:{self.name}")
        if self.start_error is not None:
            raise self.start_error

    def stop(self):
        self.events.append(f"stop:{self.name}")
        if self.stop_error is not None:
            raise self.stop_error

    def write_series(self, path):
        self.events.append(f"write:{self.name}")


def test_concurrency_group_releases_owned_samplers_in_reverse_order():
    events = []
    group = ConcurrencyWatcherGroup(
        {name: cast(ConcurrencyWatcher, Sampler(name, events)) for name in ("a", "b")}
    )
    group.start()
    group.stop()
    group.stop()
    assert events == ["start:a", "start:b", "stop:b", "stop:a"]


@pytest.mark.parametrize("error_type", [TimeoutError, asyncio.CancelledError])
def test_partial_group_start_preserves_failure_and_releases_only_owned(error_type):
    events = []
    primary = error_type("start b")
    group = ConcurrencyWatcherGroup(
        {
            "a": cast(
                ConcurrencyWatcher,
                Sampler("a", events, stop_error=RuntimeError("cleanup a")),
            ),
            "b": cast(ConcurrencyWatcher, Sampler("b", events, start_error=primary)),
            "c": cast(ConcurrencyWatcher, Sampler("c", events)),
        }
    )
    with pytest.raises(error_type) as caught:
        group.start()
    assert caught.value is primary
    assert events == ["start:a", "start:b", "stop:a"]
    assert "cleanup a" in " ".join(primary.__notes__)


def test_group_cleanup_attempts_every_owned_sampler_after_a_failure():
    events = []
    group = ConcurrencyWatcherGroup(
        {
            "a": cast(ConcurrencyWatcher, Sampler("a", events)),
            "b": cast(
                ConcurrencyWatcher,
                Sampler("b", events, stop_error=RuntimeError("cleanup b")),
            ),
        }
    )
    group.start()
    with pytest.raises(RuntimeError, match="cleanup b"):
        group.stop()
    assert events == ["start:a", "start:b", "stop:b", "stop:a"]


def test_resource_group_unwinds_outer_sampler_when_inner_start_fails(tmp_path: Path):
    events = []
    primary = TimeoutError("inner startup")
    group = ResourceWatcherGroup(
        cast(ResourceWatcher, Sampler("resources", events)),
        tmp_path / "series.json",
        inner=Sampler("inner", events, start_error=primary),
    )
    with pytest.raises(TimeoutError) as caught:
        group.start()
    assert caught.value is primary
    assert events == [
        "start:resources",
        "start:inner",
        "stop:resources",
        "write:resources",
    ]


def test_resource_group_stops_and_writes_after_inner_cleanup_failure(tmp_path: Path):
    events = []
    group = ResourceWatcherGroup(
        cast(ResourceWatcher, Sampler("resources", events)),
        tmp_path / "series.json",
        inner=Sampler("inner", events, stop_error=RuntimeError("inner cleanup")),
    )
    group.start()
    with pytest.raises(RuntimeError, match="inner cleanup"):
        group.stop()
    assert events == [
        "start:resources",
        "start:inner",
        "stop:inner",
        "stop:resources",
        "write:resources",
    ]


@pytest.mark.parametrize("error_type", [TimeoutError, asyncio.CancelledError])
def test_k6_keeps_primary_failure_when_sampler_cleanup_also_fails(error_type):
    events = []
    primary = error_type("load failure")

    class FailedLoad(FakeRunK6):
        def run(self, inputs):
            raise primary

    watcher = Sampler("watcher", events, stop_error=RuntimeError("sampler cleanup"))
    with pytest.raises(error_type) as caught:
        RunK6Task(run_k6=FailedLoad(), watcher=watcher).run(TaskInputs.empty())
    assert caught.value is primary
    assert events == ["start:watcher", "stop:watcher"]
    assert "sampler cleanup" in " ".join(primary.__notes__)


def test_k6_retains_all_nested_cleanup_failures(tmp_path: Path):
    events = []
    primary = TimeoutError("load failure")

    class FailedLoad(FakeRunK6):
        def run(self, inputs):
            raise primary

    class FailedWriter(Sampler):
        def write_series(self, path):
            super().write_series(path)
            raise OSError("series failure")

    watcher = ResourceWatcherGroup(
        cast(
            ResourceWatcher,
            FailedWriter("resources", events, stop_error=RuntimeError("outer failure")),
        ),
        tmp_path / "series.json",
        inner=Sampler("inner", events, stop_error=RuntimeError("inner failure")),
    )
    with pytest.raises(TimeoutError) as caught:
        RunK6Task(run_k6=FailedLoad(), watcher=watcher).run(TaskInputs.empty())
    assert caught.value is primary
    notes = " ".join(primary.__notes__)
    for message in ("inner failure", "outer failure", "series failure"):
        assert message in notes
    assert events == [
        "start:resources",
        "start:inner",
        "stop:inner",
        "stop:resources",
        "write:resources",
    ]
    watcher.stop()
    assert events.count("write:resources") == 1


def test_failed_first_acquisition_owns_nothing_and_does_not_write():
    from nanolab.tasks.loadtest.sampling import SamplingGroup

    events = []
    group = SamplingGroup(
        [Sampler("first", events, start_error=TimeoutError("startup"))],
        after_stop=lambda: events.append("write"),
    )
    with pytest.raises(TimeoutError, match="startup"):
        group.start()
    group.stop()
    assert events == ["start:first"]


def test_duplicate_start_preserves_ownership_and_stopped_group_can_restart():
    from nanolab.tasks.loadtest.sampling import SamplingGroup

    events = []
    group = SamplingGroup([Sampler("first", events)])
    group.start()
    with pytest.raises(RuntimeError, match="already started"):
        group.start()
    group.stop()
    group.start()
    group.stop()
    assert events == ["start:first", "stop:first"] * 2


def test_empty_group_does_not_claim_evidence_ownership():
    from nanolab.tasks.loadtest.sampling import SamplingGroup

    events = []
    group = SamplingGroup([], after_stop=lambda: events.append("write"))
    group.start()
    group.stop()
    assert events == []


def test_cleanup_rethrowing_primary_does_not_attach_self_as_secondary():
    from nanolab.tasks.loadtest.sampling import sample_during

    events = []
    primary = TimeoutError("same error")
    with (
        pytest.raises(TimeoutError) as caught,
        sample_during(Sampler("first", events, stop_error=primary)),
    ):
        raise primary
    assert caught.value is primary
    assert not getattr(primary, "__notes__", ())
    assert events == ["start:first", "stop:first"]


@pytest.mark.parametrize("kind", ["concurrency", "resource", "replica"])
@pytest.mark.parametrize("launched", [False, True])
def test_concrete_sampler_compensates_interrupted_thread_start(
    monkeypatch, kind, launched
):
    import threading
    from types import SimpleNamespace
    from typing import Any

    from nanolab.tasks.loadtest.autoscaling import ReplicaWatcher
    from nanolab.tasks.loadtest.sampling import SamplingGroup
    from tests.tasks.loadtest.test_concurrency import _StubProbe

    if kind == "concurrency":
        watcher = ConcurrencyWatcher(_StubProbe(2, 2), poll_interval_seconds=60)
    elif kind == "resource":
        probe = cast(Any, SimpleNamespace(read=lambda _elapsed: (), timeout_seconds=0))
        watcher = ResourceWatcher(probe, poll_interval_seconds=60)
    else:
        probe = cast(
            Any, SimpleNamespace(ready_replicas=lambda: 1, desired_replicas=lambda: 1)
        )
        watcher = ReplicaWatcher(probe, poll_interval_seconds=60)
    group = SamplingGroup((watcher,))
    start = threading.Thread.start
    threads = []
    primary = KeyboardInterrupt("cancel during startup")

    def interrupted(thread):
        threads.append(thread)
        if launched:
            start(thread)
        raise primary

    monkeypatch.setattr(threading.Thread, "start", interrupted)
    try:
        with pytest.raises(KeyboardInterrupt) as caught:
            group.start()
        assert caught.value is primary
        assert not any(thread.is_alive() for thread in threads)
        assert watcher._thread is None
        # Failed startup does not poison the reusable adapter.
        monkeypatch.setattr(threading.Thread, "start", start)
        group.start()
        group.stop()
        assert watcher._thread is None
    finally:
        # A red regression must not itself leak its real fixture thread.
        watcher._stop.set()
        for thread in threads:
            if thread.ident is not None:
                thread.join(timeout=2)


def test_thread_launch_cancellation_preserves_cleanup_error(monkeypatch):
    import threading

    from nanolab.tasks.loadtest.sampling import start_sampling_thread

    stopped = threading.Event()
    start = threading.Thread.start
    join = threading.Thread.join
    primary = KeyboardInterrupt("launch cancelled")
    threads = []

    def interrupted(thread):
        threads.append(thread)
        start(thread)
        raise primary

    def cleanup_failure(thread):
        join(thread, timeout=2)
        raise RuntimeError("join reporting failed")

    def sample():
        stopped.wait()

    monkeypatch.setattr(threading.Thread, "start", interrupted)
    monkeypatch.setattr(threading.Thread, "join", cleanup_failure)
    with pytest.raises(KeyboardInterrupt) as caught:
        start_sampling_thread(target=sample, stop=stopped, name="fixture")
    assert caught.value is primary
    assert "join reporting failed" in " ".join(primary.__notes__)
    assert stopped.is_set()
    assert all(not thread.is_alive() for thread in threads)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("error_type", [KeyboardInterrupt, RuntimeError])
def test_cancelled_unpublished_worker_cannot_sample_even_after_restart(
    monkeypatch, restart, error_type
):
    import threading
    from types import SimpleNamespace
    from typing import Any

    from nanolab.tasks.loadtest.sampling import SamplingGroup

    release = threading.Event()
    entered = threading.Event()
    replacement_sampled = threading.Event()
    workers = []
    reads = []
    primary = error_type("cancel before worker identity is published")
    original_thread = threading.Thread

    class DelayedBootstrapThread(original_thread):
        # CPython internals are used only to force the real native-launch race.
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.started_event = cast(Any, self)._started
            self.original_wait = self.started_event.wait

            def interrupted_wait(timeout=None):
                assert entered.wait(2)
                raise primary

            self.started_event.wait = interrupted_wait
            workers.append(self)

        def _bootstrap_inner(self):
            entered.set()
            release.wait(5)
            cast(Any, super())._bootstrap_inner()

    def read(_elapsed):
        worker = threading.current_thread()
        reads.append(worker)
        if worker not in workers:
            replacement_sampled.set()
        return ()

    probe = cast(Any, SimpleNamespace(read=read, timeout_seconds=0))
    watcher = ResourceWatcher(probe, poll_interval_seconds=60)
    group = SamplingGroup((watcher,))
    try:
        with monkeypatch.context() as launch_patch:
            launch_patch.setattr(
                "nanolab.tasks.loadtest.sampling.threading.Thread",
                DelayedBootstrapThread,
            )
            with pytest.raises(error_type) as caught:
                group.start()
        assert caught.value is primary
        group.stop()
        worker = workers[0]
        assert worker.ident is None
        assert watcher._thread is None
        assert reads == []
        worker.started_event.wait = worker.original_wait
        if restart:
            group.start()
            assert replacement_sampled.wait(2)
            assert not watcher._stop.is_set()
        release.set()
        assert worker.original_wait(2)
        worker.join(timeout=2)
        # The cancelled launch must exit even while the restarted sampler is live.
        assert worker not in reads
        assert not worker.is_alive()
    finally:
        for worker in workers:
            worker.started_event.wait = worker.original_wait
        release.set()
        group.stop()
        watcher._stop.set()
        for worker in workers:
            assert worker.original_wait(2)
            worker.join(timeout=2)
            assert not worker.is_alive()
