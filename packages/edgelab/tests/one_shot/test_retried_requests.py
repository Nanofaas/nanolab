"""An answered request is complete, also when NanoFaaS had to dispatch it again."""

import json
from types import SimpleNamespace

import pytest

from edgelab.tasks.conservation import evaluate_conservation
from edgelab.tasks.experiment import campaign_attempts
from edgelab.tasks.verification import verify_observations

ROW = {"originalId": "x", "origin": "cloud", "function": "work", "epoch": 0}
PROOF = {
    **ROW,
    "executionId": "x",
    "incarnation": "replica",
    "dispatchAttempt": "1",
    "destination": "cloud",
    "state": "RELEASED",
    "responseStatus": "success",
    "handlerStarted": True,
    "occupancySeconds": 0.1,
}
AGAIN = {**PROOF, "incarnation": "other", "dispatchAttempt": "2"}
FAILED = {**PROOF, "responseStatus": "error"}


def judge(folder, *, first=(), retried=(), max_retries):
    for name, rows in (("physical", first), ("retried-proofs", retried)):
        (folder / f"{name}.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows)
        )
    run = SimpleNamespace(run_dir=folder)
    if max_retries:
        run.max_retries = max_retries
    attempts = campaign_attempts(run)
    # A request sent straight to the cloud: no execution node in the answer.
    results = [{**ROW, "executionId": "x", "success": True}]
    violations, _ = verify_observations(
        attempts,
        results,
        profile=SimpleNamespace(
            functions=[{"function": "work", "serviceSeconds": 0.1}]
        ),
        tolerance=0.35,
        nodes=["cloud"],
        cloud="cloud",
        max_retries=max_retries,
    )
    evidence = evaluate_conservation([ROW], [ROW], attempts, results)
    return evidence, evidence.violations + violations


@pytest.mark.parametrize("first", [(), (FAILED,)], ids=["never ran", "ran and failed"])
def test_an_observation_counts_a_retried_answer_as_completed(tmp_path, first):
    evidence, violations = judge(tmp_path, first=first, retried=[AGAIN], max_retries=3)
    assert violations == []
    assert (evidence.completed, evidence.censored) == (1, 0)


def test_without_retries_a_second_dispatch_is_not_evidence(tmp_path):
    evidence, violations = judge(tmp_path, retried=[AGAIN], max_retries=0)
    assert violations
    assert (evidence.completed, evidence.censored) == (0, 1)


def test_one_dispatch_that_ran_twice_is_still_a_violation(tmp_path):
    twice = {**AGAIN, "incarnation": "third"}
    _, violations = judge(tmp_path, retried=[AGAIN, twice], max_retries=3)
    assert "multiple physical attempts for an original" in violations


def test_a_dispatch_beyond_the_allowed_retries_is_a_violation(tmp_path):
    fifth = {**AGAIN, "dispatchAttempt": "5"}
    assert judge(tmp_path, retried=[fifth], max_retries=3)[1]
