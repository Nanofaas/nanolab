from pathlib import Path

import pytest
from sonata_engine import (
    JournalConfig,
    TaskInputs,
    Workflow,
    WorkflowTopologyMismatchError,
)
from sonata_tasks.execution.models import TaskResult
from sonata_tasks.testing import RecordingExecutor

from nanolab.tasks.function import RegistrationRefusedError
from nanolab.tasks.http_function import (
    HttpExecutionSuccessTask,
    HttpFunctionEnqueueTask,
    HttpFunctionRegisterTask,
    HttpFunctionReplicaStatusTask,
)
from nanolab.tasks.manifest import FunctionManifest


@pytest.mark.parametrize(
    "body",
    [
        "",
        "not-json",
        "[]",
        '{"function":"other","replicas":1}',
        '{"function":"fn","replicas":2}',
        '{"function":"fn","replicas":true}',
    ],
)
def test_set_replicas_rejects_invalid_response_contract(body):
    from nanolab.tasks.http_function import HttpFunctionSetReplicasTask

    executor = RecordingExecutor(results=[_result(0, stdout=body)])
    task = HttpFunctionSetReplicasTask(
        "fn", replicas=1, endpoint="http://cp", executor=executor, role="stack"
    )
    with pytest.raises(RuntimeError, match="replica"):
        task.run(TaskInputs.empty())


def test_set_replicas_accepts_the_actual_put_record():
    from nanolab.tasks.http_function import HttpFunctionSetReplicasTask

    executor = RecordingExecutor(
        results=[_result(0, stdout='{"function":"fn","replicas":1}')]
    )
    task = HttpFunctionSetReplicasTask(
        "fn", replicas=1, endpoint="http://cp", executor=executor, role="stack"
    )
    outcome = task.run(TaskInputs.empty())
    assert outcome.value is not None and outcome.value.return_code == 0


def _result(code: int, *, stdout: str = "", stderr: str = "") -> TaskResult:
    return TaskResult(
        task_id="",
        status="passed" if code in {0, 22} else "failed",
        return_code=code,
        expected_exit_codes=frozenset({0, 22}),
        stdout=stdout,
        stderr=stderr,
    )


def _task(executor: RecordingExecutor, **kwargs: object) -> HttpFunctionRegisterTask:
    return HttpFunctionRegisterTask(
        FunctionManifest("word-stats", "registry/word-stats:v1"),
        endpoint="http://control-plane",
        executor=executor,
        role="stack",
        cwd=Path("/workspace"),
        **kwargs,  # type: ignore[arg-type]
    )


MATCHING = (
    '{"name":"word-stats","image":"registry/word-stats:v1",'
    '"requestedExecutionMode":"DEPLOYMENT"}'
)
DIFFERENT = (
    '{"name":"word-stats","image":"registry/other:v1",'
    '"requestedExecutionMode":"DEPLOYMENT"}'
)


def _posts(executor: RecordingExecutor) -> int:
    return sum("--data" in spec.argv for spec in executor.seen)


def test_register_creates_an_absent_function() -> None:
    executor = RecordingExecutor(results=[_result(0, stdout="\n404"), _result(0)])

    assert _task(executor).register(TaskInputs.empty()) == "created"
    lookup = executor.seen[0]
    assert lookup.argv[-1] == "http://control-plane/v1/functions/word-stats"
    assert "--retry-connrefused" in lookup.argv
    assert lookup.role == "stack"
    assert lookup.options.cwd == Path("/workspace")
    assert _posts(executor) == 1


def test_register_borrows_a_matching_registration_without_posting() -> None:
    """The control plane restores its catalog on restart (`FunctionCatalogRestorer`).

    A registration that is already there with this manifest is used, not
    re-created, and not this run's to delete.
    """
    executor = RecordingExecutor(results=[_result(0, stdout=f"{MATCHING}\n200")])

    assert _task(executor).register(TaskInputs.empty()) == "borrowed"
    assert _posts(executor) == 0


@pytest.mark.parametrize(
    "lookup",
    [
        _result(0, stdout=f"{DIFFERENT}\n200"),
        _result(0, stdout="not-json\n200"),
        _result(0, stdout="\n500"),
        _result(7, stderr="unreachable"),
    ],
    ids=["different", "invalid", "server-error", "unreachable"],
)
def test_register_refuses_without_posting_when_the_name_is_not_free(
    lookup: TaskResult,
) -> None:
    executor = RecordingExecutor(results=[lookup])

    with pytest.raises(RegistrationRefusedError):
        _task(executor).register(TaskInputs.empty())

    assert _posts(executor) == 0


def test_a_conflict_matching_the_manifest_is_a_retried_post_that_landed() -> None:
    """Curl retries a POST on 503; if the first attempt landed, the retry gets 409.

    ponytail: a concurrent run registering the identical manifest between the
    lookup and the POST is indistinguishable, and is counted as created.
    """
    executor = RecordingExecutor(
        results=[
            _result(0, stdout="\n404"),
            _result(22),
            _result(0, stdout=f"{MATCHING}\n200"),
        ]
    )

    assert _task(executor).register(TaskInputs.empty()) == "created"


def test_a_conflict_with_another_manifest_after_the_lookup_is_refused() -> None:
    executor = RecordingExecutor(
        results=[
            _result(0, stdout="\n404"),
            _result(22),
            _result(0, stdout=f"{DIFFERENT}\n200"),
        ]
    )

    with pytest.raises(RegistrationRefusedError, match="different"):
        _task(executor).register(TaskInputs.empty())


@pytest.mark.parametrize(
    "results",
    [
        [_result(7, stderr="unreachable")],
        [_result(22, stderr="bad request"), _result(0, stdout="\n404")],
    ],
    ids=["transport", "rejected-and-absent"],
)
def test_a_failed_post_after_an_absent_lookup_is_left_to_compensation(
    results: list[TaskResult],
) -> None:
    """Leave a failed POST to compensation, since the lookup found it absent.

    Whatever the POST left behind is this run's, so a plain error lets
    `function_resource` delete it.
    """
    executor = RecordingExecutor(results=[_result(0, stdout="\n404"), *results])

    with pytest.raises(RuntimeError) as caught:
        _task(executor).register(TaskInputs.empty())

    assert not isinstance(caught.value, RegistrationRefusedError)


def test_register_fingerprint_covers_verification_configuration() -> None:
    first = _task(RecordingExecutor(), expected_backend="kubernetes")
    second = _task(RecordingExecutor(), expected_backend="docker")
    prefix = _task(
        RecordingExecutor(),
        expected_backend="kubernetes",
        expected_endpoint_prefix="http://worker/",
    )

    assert first._fingerprint_payload() != second._fingerprint_payload()
    assert first._fingerprint_payload() != prefix._fingerprint_payload()


def test_register_fingerprint_is_stable_for_reordered_manifest_mappings() -> None:
    one = FunctionManifest(
        "word-stats",
        "registry/word-stats:v1",
        resources={"limits": {"cpu": "1", "memory": "1Gi"}},
    )
    two = FunctionManifest(
        "word-stats",
        "registry/word-stats:v1",
        resources={"limits": {"memory": "1Gi", "cpu": "1"}},
    )
    first = HttpFunctionRegisterTask(
        one,
        endpoint="http://control-plane",
        executor=RecordingExecutor(target_key="stack"),
        role="stack",
    )
    second = HttpFunctionRegisterTask(
        two,
        endpoint="http://control-plane",
        executor=RecordingExecutor(target_key="stack"),
        role="stack",
    )

    assert first._fingerprint_payload() == second._fingerprint_payload()


def test_polling_and_enqueue_fingerprints_cover_semantic_configuration() -> None:
    executor = RecordingExecutor(target_key="stack")
    status = HttpFunctionReplicaStatusTask(
        "word-stats",
        replicas=2,
        endpoint="http://control-plane",
        executor=executor,
        role="stack",
        timeout_seconds=10,
    )
    changed_status = HttpFunctionReplicaStatusTask(
        "word-stats",
        replicas=3,
        endpoint="http://control-plane",
        executor=executor,
        role="stack",
        timeout_seconds=10,
    )
    enqueue = HttpFunctionEnqueueTask(
        "word-stats",
        payload='{"text":"one"}',
        endpoint="http://control-plane",
        executor=executor,
        role="stack",
        idempotency_key="request-1",
    )
    changed_enqueue = HttpFunctionEnqueueTask(
        "word-stats",
        payload='{"text":"two"}',
        endpoint="http://control-plane",
        executor=executor,
        role="stack",
        idempotency_key="request-1",
    )
    success = HttpExecutionSuccessTask(
        endpoint="http://control-plane",
        executor=executor,
        role="stack",
        expected_status_code=200,
    )
    changed_success = HttpExecutionSuccessTask(
        endpoint="http://control-plane",
        executor=executor,
        role="stack",
        expected_status_code=202,
    )

    assert status._fingerprint_payload() != changed_status._fingerprint_payload()
    assert enqueue._fingerprint_payload() != changed_enqueue._fingerprint_payload()
    assert success._fingerprint_payload() != changed_success._fingerprint_payload()
    assert "request-1" not in repr(enqueue._fingerprint_payload())


def test_journal_resume_accepts_same_polling_config_and_rejects_changed_config(
    tmp_path: Path,
) -> None:
    journal = JournalConfig(tmp_path / "replicas.jsonl")

    def workflow(replicas: int, executor: RecordingExecutor) -> Workflow:
        result = Workflow("replica-status")
        result.add(
            HttpFunctionReplicaStatusTask(
                "word-stats",
                replicas=replicas,
                endpoint="http://control-plane",
                executor=executor,
                role="stack",
                timeout_seconds=1,
                poll_seconds=0.01,
            )
        )
        return result

    matching = _result(0, stdout='{"desiredReplicas":2,"readyReplicas":2}')
    workflow(2, RecordingExecutor(target_key="stack", results=[matching])).run(
        journal=journal
    )
    workflow(2, RecordingExecutor(target_key="stack", results=[matching])).run(
        journal=journal, resume=True
    )

    with pytest.raises(WorkflowTopologyMismatchError):
        workflow(3, RecordingExecutor(target_key="stack")).run(
            journal=journal, resume=True
        )
