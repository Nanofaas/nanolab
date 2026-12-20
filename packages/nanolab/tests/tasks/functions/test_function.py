from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from sonata_engine import Resource, TaskInputs
from sonata_tasks.command import CommandTask
from sonata_tasks.tasks.models import CommandTaskSpec, TaskResult
from sonata_tasks.testing import RecordingExecutor

from nanolab.tasks.function import (
    Ownership,
    RegistrationRefusedError,
    function_resource,
)
from nanolab.tasks.http_function import HttpFunctionDeleteTask, HttpFunctionRegisterTask
from nanolab.tasks.manifest import FunctionManifest
from nanolab.tasks.resource_tasks import acquire_now, release_now, resource_of


@dataclass
class ScriptedExecutor:
    """Records specs and replays a result per matched argv fragment."""

    responses: dict[str, TaskResult] = field(default_factory=dict)
    seen: list[CommandTaskSpec] = field(default_factory=list)

    def binding_key(self, role: str) -> str:
        return f"test:{role}"

    def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
        self.seen.append(task)
        joined = " ".join(task.argv)
        for fragment, result in self.responses.items():
            if fragment in joined:
                return result
        return TaskResult(task_id="", status="passed", return_code=0)

    @property
    def titles(self) -> list[str]:
        return [spec.summary for spec in self.seen]


@dataclass
class _Registration:
    """A register whose verdict the test picks, recorded like a command."""

    executor: ScriptedExecutor
    ownership: Ownership = "created"
    error: BaseException | None = None
    title: str = "Register word-stats"

    def register(self, inputs: TaskInputs) -> Ownership:
        self.executor.seen.append(
            CommandTaskSpec(task_id="", summary=self.title, argv=("register",))
        )
        if self.error is not None:
            raise self.error
        return self.ownership


def _task(title: str, executor: ScriptedExecutor, *argv: str) -> CommandTask:
    return CommandTask(title=title, argv=argv or (title,), executor=executor)


def _resource(
    executor: ScriptedExecutor,
    *,
    ownership: Ownership = "created",
    error: BaseException | None = None,
    **kwargs: object,
) -> Resource[Ownership]:
    return function_resource(
        name="word-stats",
        register=_Registration(executor, ownership, error),
        delete=_task("Delete word-stats", executor, "delete"),
        **kwargs,  # type: ignore[arg-type]
    )


def test_it_names_the_pair_after_the_function() -> None:
    resource = _resource(ScriptedExecutor())

    assert resource.title == "Acquire word-stats"
    assert resource.release_title == "Release word-stats"


def test_a_created_function_is_deleted_on_release() -> None:
    executor = ScriptedExecutor()
    resource = _resource(executor)

    ownership = acquire_now(resource, TaskInputs.empty())
    release_now(resource, TaskInputs.empty(), ownership)

    assert ownership == "created"
    assert executor.titles == ["Register word-stats", "Delete word-stats"]


def test_a_borrowed_function_is_left_registered_on_release() -> None:
    executor = ScriptedExecutor()
    resource = _resource(executor, ownership="borrowed")

    ownership = acquire_now(resource, TaskInputs.empty())
    release_now(resource, TaskInputs.empty(), ownership)

    assert ownership == "borrowed"
    assert executor.titles == ["Register word-stats"]


def test_a_resumed_run_deletes_the_function_its_crashed_attempt_registered(
    tmp_path: Path,
) -> None:
    """The ledger marks the function this run registered, so a resume owns it.

    A crashed attempt leaves its function registered; the rerun finds the same
    manifest there and would call it borrowed, leaving it behind for good.
    """
    ledger = tmp_path / "owned-functions"
    crashed = ScriptedExecutor()
    acquire_now(_resource(crashed, ledger=ledger), TaskInputs.empty())

    executor = ScriptedExecutor()
    resource = _resource(executor, ownership="borrowed", ledger=ledger)
    ownership = acquire_now(resource, TaskInputs.empty())
    release_now(resource, TaskInputs.empty(), ownership)

    assert ownership == "created"
    assert executor.titles == ["Register word-stats", "Delete word-stats"]
    assert not (ledger / "word-stats").exists()


def test_a_ledger_does_not_claim_a_function_this_run_never_registered(
    tmp_path: Path,
) -> None:
    ledger = tmp_path / "owned-functions"
    resource = _resource(ScriptedExecutor(), ownership="borrowed", ledger=ledger)

    ownership = acquire_now(resource, TaskInputs.empty())

    assert ownership == "borrowed"
    # Nor after a crash: a later resume must still find it borrowed.
    assert not (ledger / "word-stats").exists()


def test_a_refused_register_leaves_no_claim_for_a_resume(tmp_path: Path) -> None:
    """Claim nothing after a refused register.

    Reproduced: the refused attempt's marker made a resume call another
    operator's identical function its own, and delete it on release.
    """
    ledger = tmp_path / "owned-functions"
    refused = _resource(
        ScriptedExecutor(), error=RegistrationRefusedError("taken"), ledger=ledger
    )
    with pytest.raises(RegistrationRefusedError):
        acquire_now(refused, TaskInputs.empty())

    executor = ScriptedExecutor()
    resource = _resource(executor, ownership="borrowed", ledger=ledger)
    ownership = acquire_now(resource, TaskInputs.empty())
    release_now(resource, TaskInputs.empty(), ownership)

    assert ownership == "borrowed"
    assert executor.titles == ["Register word-stats"]


def test_a_refused_resume_keeps_the_claim_of_an_earlier_attempt(
    tmp_path: Path,
) -> None:
    """A function an earlier attempt registered stays this run's to delete."""
    ledger = tmp_path / "owned-functions"
    acquire_now(_resource(ScriptedExecutor(), ledger=ledger), TaskInputs.empty())
    refused = _resource(
        ScriptedExecutor(), error=RegistrationRefusedError("taken"), ledger=ledger
    )
    with pytest.raises(RegistrationRefusedError):
        acquire_now(refused, TaskInputs.empty())

    assert (ledger / "word-stats").is_file()


def test_a_journal_from_before_ownership_still_deletes() -> None:
    """A run journalled before ownership was recorded released with None."""
    executor = ScriptedExecutor()

    _resource(executor).release.run(replace(TaskInputs.empty(), _upstream=None))

    assert executor.titles == ["Delete word-stats"]


def test_readiness_tasks_run_after_the_register_in_order() -> None:
    executor = ScriptedExecutor()
    resource = _resource(
        executor,
        readiness=(
            _task("Wait for word-stats", executor, "wait"),
            _task("Roll out word-stats", executor, "rollout"),
        ),
    )

    acquire_now(resource, TaskInputs.empty())

    assert executor.titles == [
        "Register word-stats",
        "Wait for word-stats",
        "Roll out word-stats",
    ]


def test_a_failed_register_deletes_best_effort_before_propagating() -> None:
    """Delete best-effort when register fails, before propagating.

    The engine never releases an acquire that did not pass, so a register that
    created the function before failing would leak it.
    """
    executor = ScriptedExecutor()
    resource = _resource(executor, error=RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        acquire_now(resource, TaskInputs.empty())

    assert executor.titles == ["Register word-stats", "Delete word-stats"]


def test_a_refused_register_deletes_nothing() -> None:
    """A name held by another registration is not this run's to remove."""
    executor = ScriptedExecutor()
    resource = _resource(executor, error=RegistrationRefusedError("taken"))

    with pytest.raises(RegistrationRefusedError, match="taken"):
        acquire_now(resource, TaskInputs.empty())

    assert executor.titles == ["Register word-stats"]


def test_a_failed_readiness_deletes_what_the_register_created() -> None:
    executor = ScriptedExecutor(
        responses={
            "wait": TaskResult(
                task_id="", status="failed", return_code=1, stderr="timeout"
            )
        }
    )
    resource = _resource(
        executor, readiness=(_task("Wait for word-stats", executor, "wait"),)
    )

    with pytest.raises(RuntimeError, match="timeout"):
        acquire_now(resource, TaskInputs.empty())

    assert executor.titles[-1] == "Delete word-stats"


def test_a_failed_readiness_leaves_a_borrowed_function_alone() -> None:
    executor = ScriptedExecutor(
        responses={
            "wait": TaskResult(
                task_id="", status="failed", return_code=1, stderr="timeout"
            )
        }
    )
    resource = _resource(
        executor,
        ownership="borrowed",
        readiness=(_task("Wait for word-stats", executor, "wait"),),
    )

    with pytest.raises(RuntimeError, match="timeout"):
        acquire_now(resource, TaskInputs.empty())

    assert "Delete word-stats" not in executor.titles


def test_a_failed_compensation_is_noted_without_masking_the_original_error() -> None:
    executor = ScriptedExecutor(
        responses={
            "delete": TaskResult(
                task_id="", status="failed", return_code=1, stderr="cleanup unavailable"
            ),
        }
    )
    resource = _resource(executor, error=RuntimeError("conflict"))

    with pytest.raises(RuntimeError, match="conflict") as captured:
        acquire_now(resource, TaskInputs.empty())

    notes = getattr(captured.value, "__notes__", [])
    assert len(notes) == 1
    assert "cleanup unavailable" in notes[0]


def test_requires_is_carried_onto_the_resource() -> None:
    helm = resource_of(
        "Acquire helm release",
        lambda _inputs: None,
        lambda _inputs, _value: None,
    )
    resource = _resource(ScriptedExecutor(), requires=(helm,))

    assert [dependency.title for dependency in resource.requires] == [
        "Acquire helm release"
    ]


def test_a_function_always_releases_itself() -> None:
    """Declare the function so opt-out retention still releases it.

    `keep` is for the VM and the platform on it, both expensive to rebuild.
    A registration costs a second to redo and, left behind, makes the next run
    fail with 409 — which it did, twice. Under opt-out retention a function that
    did not declare itself would be kept, so it declares itself.
    """
    assert _resource(ScriptedExecutor()).always_release is True
    assert _resource(ScriptedExecutor(), always_release=False).always_release is False


# The same lifecycle over the real HTTP register and delete: what issue #87 asks
# to exercise end to end.

MANIFEST = FunctionManifest("word-stats", "registry/word-stats:v1")
OTHER = (
    '{"name":"word-stats","image":"registry/other:v1",'
    '"requestedExecutionMode":"DEPLOYMENT"}'
)


def _http(code: int, stdout: str = "") -> TaskResult:
    return TaskResult(task_id="", status="passed", return_code=code, stdout=stdout)


def _http_resource(
    executor: RecordingExecutor, **kwargs: object
) -> Resource[Ownership]:
    return function_resource(
        name="word-stats",
        register=HttpFunctionRegisterTask(
            MANIFEST, endpoint="http://cp", executor=executor, role="host"
        ),
        delete=HttpFunctionDeleteTask(
            "word-stats", endpoint="http://cp", executor=executor, role="host"
        ),
        **kwargs,  # type: ignore[arg-type]
    )


def _methods(executor: RecordingExecutor) -> list[str]:
    """Name each curl by its HTTP method, and anything else by its argv[0]."""
    return [
        spec.argv[0]
        if spec.argv[0] != "curl"
        else "DELETE"
        if "DELETE" in spec.argv
        else "POST"
        if "--data" in spec.argv
        else "GET"
        for spec in executor.seen
    ]


@pytest.mark.parametrize(
    "results",
    [
        # Already registered with another manifest: never POSTed.
        [_http(0, f"{OTHER}\n200")],
        # Absent when looked up, then a 409 for another manifest.
        [_http(0, "\n404"), _http(22), _http(0, f"{OTHER}\n200")],
    ],
    ids=["before-post", "after-post"],
)
def test_a_conflict_with_another_manifest_sends_no_delete(
    results: list[TaskResult],
) -> None:
    executor = RecordingExecutor(results=results)

    with pytest.raises(RegistrationRefusedError):
        acquire_now(_http_resource(executor), TaskInputs.empty())

    assert "DELETE" not in _methods(executor)


def test_a_readiness_failure_after_creation_deletes_the_function() -> None:
    executor = RecordingExecutor(
        results=[
            _http(0, "\n404"),
            _http(0),
            TaskResult(task_id="", status="failed", return_code=1, stderr="not ready"),
            _http(0, "204"),
        ]
    )
    readiness = CommandTask(
        title="Wait for word-stats", argv=("wait",), executor=executor
    )

    with pytest.raises(RuntimeError, match="not ready"):
        acquire_now(
            _http_resource(executor, readiness=(readiness,)), TaskInputs.empty()
        )

    assert _methods(executor) == ["GET", "POST", "wait", "DELETE"]


def test_a_failed_delete_fails_the_release() -> None:
    executor = RecordingExecutor(results=[_http(0, "500")])

    with pytest.raises(RuntimeError, match="500"):
        release_now(_http_resource(executor), TaskInputs.empty(), "created")
