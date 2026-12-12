"""Exercise actual bounded collection across repeated passes without live VMs."""

import json
from contextlib import nullcontext
from threading import Lock
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from nanolab.tasks.one_shot import experiment


@pytest.mark.parametrize("late_arrivals", [False, True])
def test_unrecoverable_prefix_does_not_starve_new_available_proofs(
    tmp_path, monkeypatch, late_arrivals
):
    now = [0.0]
    lock = Lock()
    queries = []
    rows = [
        {
            "event": "result",
            "phase": "campaign",
            "originalId": identity,
            "executionId": identity,
            "terminalExecutionId": identity,
            "function": "work",
            "statusCode": 200,
        }
        for identity in [
            *(f"old-{i}" for i in range(64)),
            *(f"new-{i}" for i in range(16)),
        ]
    ]
    (tmp_path / "generator.jsonl").write_text(
        "".join(
            json.dumps({"msg": json.dumps(row)}) + "\n"
            for row in (rows[:64] if late_arrivals else rows)
        )
    )

    class DormantThread:
        def __init__(self, **kwargs):
            pass

        def start(self):
            pass

    class Passes:
        count = 0

        def wait(self, _):
            self.count += 1
            if late_arrivals and self.count == 5:
                with (tmp_path / "generator.jsonl").open("a") as stream:
                    stream.write(
                        "".join(
                            json.dumps({"msg": json.dumps(row)}) + "\n"
                            for row in rows[64:]
                        )
                    )
            return self.count > 24

        def is_set(self):
            return False

    def respond(request):
        if "/runtime/executions/" in request.url.path:
            identity = request.url.path.rsplit("/", 1)[1]
            with lock:
                now[0] += 5
                queries.append(identity)
            if identity.startswith("old"):
                return httpx.Response(404)
            return httpx.Response(
                200,
                json={
                    "executionId": identity,
                    "incarnation": "replica",
                    "dispatchAttempt": "1",
                    "state": "RELEASED",
                    "handlerStarted": True,
                },
            )
        if request.url.path == "/runtime/status":
            return httpx.Response(200, json={})
        return httpx.Response(200, text="")

    run = SimpleNamespace(
        run_dir=tmp_path,
        topology=SimpleNamespace(
            resources=SimpleNamespace(nodes={"cloud": object()}),
            function_settings={"work": SimpleNamespace(max_replicas=1)},
            endpoints={"cloud": "endpoint"},
        ),
    )
    inputs = SimpleNamespace(resource=lambda _: "http://gateway:8080")
    monkeypatch.setattr(experiment, "Thread", DormantThread)
    monkeypatch.setattr(experiment.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        experiment, "runtime_endpoint", lambda *_args, **_kw: ("http://sdk", {})
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(experiment.httpx, "Client", lambda **_: nullcontext(client))
        collector = experiment.LiveEvidenceCollector(run, inputs, receipts=False)
        monkeypatch.setattr(collector, "stop", Passes())
        collector.collect_events = lambda: None
        collector.loop()
    collector.require_healthy()
    proofs = experiment.physical_attempts(tmp_path / "physical.jsonl")
    assert {row["originalId"] for row in proofs} == {f"new-{i}" for i in range(16)}
    assert len({identity for identity in queries if identity.startswith("old")}) == 64
    journal = [
        json.loads(line)
        for line in (tmp_path / "evidence-collection.jsonl").read_text().splitlines()
    ]
    assert journal[-1]["pendingOriginals"] == 64
    assert journal[-1]["provenOriginals"] == 16
    assert all(row["atUtc"] for row in journal)


def test_expired_collection_slice_returns_no_fictitious_progress(tmp_path, monkeypatch):
    monkeypatch.setattr(experiment.time, "monotonic", lambda: 10)
    assert experiment.collect_runtime_evidence(
        SimpleNamespace(run_dir=tmp_path), object(), [], deadline=9
    ) == ([], set())
    assert not list(tmp_path.iterdir())


def test_rows_past_proof_retention_leave_the_queue_without_a_lookup(
    tmp_path, monkeypatch
):
    finished = experiment.time.time()
    rows = [
        {
            "event": "result",
            "phase": "campaign",
            "originalId": identity,
            "executionId": identity,
            "terminalExecutionId": identity,
            "function": "work",
            "finishedAt": finished - age,
        }
        for identity, age in (
            ("stale", experiment.PROOF_RETENTION_SECONDS + 60),
            ("fresh", 5),
        )
    ]
    (tmp_path / "generator.jsonl").write_text(
        "".join(json.dumps({"msg": json.dumps(row)}) + "\n" for row in rows)
    )
    queries = []

    class DormantThread:
        def __init__(self, **kwargs):
            pass

        def start(self):
            pass

    class Passes:
        count = 0

        def wait(self, _):
            self.count += 1
            return self.count > 2

        def is_set(self):
            return False

    def respond(request):
        if "/runtime/executions/" in request.url.path:
            identity = request.url.path.rsplit("/", 1)[1]
            queries.append(identity)
            return httpx.Response(
                200,
                json={
                    "executionId": identity,
                    "incarnation": "replica",
                    "dispatchAttempt": "1",
                    "state": "RELEASED",
                    "handlerStarted": True,
                },
            )
        if request.url.path == "/runtime/status":
            return httpx.Response(200, json={})
        return httpx.Response(200, text="")

    run = SimpleNamespace(
        run_dir=tmp_path,
        topology=SimpleNamespace(
            resources=SimpleNamespace(nodes={"cloud": object()}),
            function_settings={"work": SimpleNamespace(max_replicas=1)},
            endpoints={"cloud": "endpoint"},
        ),
    )
    inputs = SimpleNamespace(resource=lambda _: "http://gateway:8080")
    monkeypatch.setattr(experiment, "Thread", DormantThread)
    monkeypatch.setattr(
        experiment, "runtime_endpoint", lambda *_args, **_kw: ("http://sdk", {})
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(experiment.httpx, "Client", lambda **_: nullcontext(client))
        collector = experiment.LiveEvidenceCollector(run, inputs, receipts=False)
        monkeypatch.setattr(collector, "stop", Passes())
        collector.collect_events = lambda: None
        collector.loop()
    collector.require_healthy()
    assert queries == ["fresh"]
    journal = [
        json.loads(line)
        for line in (tmp_path / "evidence-collection.jsonl").read_text().splitlines()
    ]
    assert journal[-1]["provenOriginals"] == 1
    assert journal[-1]["expiredOriginals"] == 1
    assert journal[-1]["pendingOriginals"] == 0


def test_refused_and_retried_rows_settle_after_one_visit(tmp_path, monkeypatch):
    """Only an executed row whose proof is still missing is read again."""
    rows = [
        {
            "event": "result",
            "phase": "campaign",
            "originalId": identity,
            "executionId": execution,
            "terminalExecutionId": execution,
            "function": "work",
            "statusCode": status,
        }
        for identity, execution, status in (
            ("rejected", None, 429),
            ("refused", "refused", 503),
            ("retried", "retried", 200),
            ("missing", "missing", 200),
        )
    ]
    (tmp_path / "generator.jsonl").write_text(
        "".join(json.dumps({"msg": json.dumps(row)}) + "\n" for row in rows)
    )
    queries = []

    class DormantThread:
        def __init__(self, **kwargs):
            pass

        def start(self):
            pass

    class Passes:
        count = 0

        def wait(self, _):
            self.count += 1
            return self.count > 3

        def is_set(self):
            return False

    def respond(request):
        if "/runtime/executions/" in request.url.path:
            identity = request.url.path.rsplit("/", 1)[1]
            queries.append(identity)
            if identity != "retried":
                return httpx.Response(404)
            return httpx.Response(
                200,
                json={
                    "executionId": identity,
                    "incarnation": "replica",
                    "dispatchAttempt": "2",
                    "state": "RELEASED",
                },
            )
        if request.url.path == "/runtime/status":
            return httpx.Response(200, json={})
        return httpx.Response(200, text="")

    run = SimpleNamespace(
        run_dir=tmp_path,
        topology=SimpleNamespace(
            resources=SimpleNamespace(nodes={"cloud": object()}),
            function_settings={"work": SimpleNamespace(max_replicas=1)},
            endpoints={"cloud": "endpoint"},
        ),
    )
    inputs = SimpleNamespace(resource=lambda _: "http://gateway:8080")
    monkeypatch.setattr(experiment, "Thread", DormantThread)
    monkeypatch.setattr(
        experiment, "runtime_endpoint", lambda *_args, **_kw: ("http://sdk", {})
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(experiment.httpx, "Client", lambda **_: nullcontext(client))
        collector = experiment.LiveEvidenceCollector(run, inputs, receipts=False)
        monkeypatch.setattr(collector, "stop", Passes())
        collector.collect_events = lambda: None
        collector.loop()
    collector.require_healthy()
    assert sorted(queries) == ["missing", "missing", "missing", "refused", "retried"]
    retried = json.loads((tmp_path / "retried-proofs.jsonl").read_text())
    assert (retried["originalId"], retried["dispatchAttempt"]) == ("retried", "2")
    assert not (tmp_path / "physical.jsonl").exists()
    assert not (tmp_path / "collection-errors.jsonl").exists()
    journal = [
        json.loads(line)
        for line in (tmp_path / "evidence-collection.jsonl").read_text().splitlines()
    ]
    assert journal[-1]["settledOriginals"] == 3
    assert journal[-1]["pendingOriginals"] == 1
    lookups = [
        json.loads(line)
        for line in (tmp_path / "evidence-lookups.jsonl").read_text().splitlines()
    ]
    assert lookups[0]["retried"] == 1


@pytest.mark.parametrize("receipts", [False, True])
def test_the_proof_strategy_is_the_callers_not_the_platforms(
    tmp_path, monkeypatch, receipts
):
    """Reproduced: with a Loki journal, qualification got no live SDK proofs.

    The collector skipped SDK proofs whenever the platform had a journal, but
    only the experiment later collects the journal's receipts.
    """

    class DormantThread:
        def __init__(self, **kwargs):
            pass

        def start(self):
            pass

    class OnePass:
        passes = 0

        def wait(self, _seconds):
            self.passes += 1
            return self.passes > 1

        def is_set(self):
            return False

    result = {"originalId": "x", "phase": "campaign", "event": "result"}
    collected = []
    monkeypatch.setattr(experiment, "Thread", DormantThread)
    monkeypatch.setattr(experiment, "generator_rows", lambda _path: [result])
    monkeypatch.setattr(
        experiment,
        "collect_runtime_evidence",
        lambda _run, _inputs, rows, **_kw: collected.append(rows),
    )
    run = SimpleNamespace(
        run_dir=tmp_path,
        settings=None,
        topology=SimpleNamespace(
            platform=SimpleNamespace(receipt_endpoint="http://loki/loki/api/v1/push")
        ),
    )
    collector = experiment.LiveEvidenceCollector(run, object(), receipts=receipts)
    monkeypatch.setattr(collector, "stop", OnePass())
    collector.collect_events = lambda: None

    collector.loop()

    collector.require_healthy()
    assert collected == ([[]] if receipts else [[result]])


@pytest.mark.parametrize("journal", [None, "http://loki/loki/api/v1/push"])
def test_the_experiment_reads_receipts_exactly_when_it_has_a_journal(
    tmp_path, monkeypatch, journal
):
    from nanolab.tasks.resource_tasks import acquire_now, resource_of

    chosen = []
    monkeypatch.setattr(
        experiment,
        "LiveEvidenceCollector",
        lambda _run, _inputs, *, receipts: chosen.append(receipts),
    )
    run = SimpleNamespace(
        run_dir=tmp_path,
        topology=SimpleNamespace(
            endpoints={},
            requires=(),
            platform=SimpleNamespace(receipt_endpoint=journal),
        ),
    )
    generator = resource_of("generator", lambda _: None, lambda *_: None)

    acquire_now(
        experiment.evidence_collector_resource(run, generator), cast(Any, object())
    )

    assert chosen == [journal is not None]
