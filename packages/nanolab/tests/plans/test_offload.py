from pathlib import Path

import pytest
from sonata_tasks.execution.bindings import RoleBindings
from sonata_tasks.tasks.models import CommandTaskSpec, TaskResult

from nanolab.config.scenario import ScenarioConfig
from nanolab.plans.offload import build_offload_plan
from nanolab.workspace.paths import discover_tool_root
from tests.conftest import source_contract_root

pytestmark = pytest.mark.nanofaas

NANOFAAS_ROOT = source_contract_root()
NANOLAB_ROOT = Path(__file__).resolve().parents[2]


class _RecordingExecutor:
    def binding_key(self, role: str) -> str:
        return f"test-recording:{role}"

    def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
        del dry_run
        return TaskResult(
            task_id=task.task_id, status="passed", return_code=0, stdout="", stderr=""
        )


def _bindings() -> RoleBindings:
    return RoleBindings({"host": _RecordingExecutor(), "stack": _RecordingExecutor()})


def _scenario() -> ScenarioConfig:
    return ScenarioConfig(workflow="offload", functions=["word-stats-java"])


def test_offload_scenario_rejects_a_backend() -> None:
    with pytest.raises(ValueError, match="backend"):
        ScenarioConfig(
            workflow="offload", backend="container", functions=["word-stats-java"]
        )


def _ids() -> list[str]:
    workflow = build_offload_plan(_scenario(), _bindings(), repo_root=NANOFAAS_ROOT)
    return [task.task_id for task in workflow.compile().tasks]


def test_plan_starts_both_control_planes_before_anything_registers() -> None:
    ids = _ids()

    assert ids.index("007.acquire-cloud-control-plane") < ids.index(
        "008.acquire-edge-control-plane"
    )
    first_register = next(
        index
        for index, name in enumerate(ids)
        if "-on-the-" in name and "acquire" in name
    )
    assert ids.index("008.acquire-edge-control-plane") < first_register


def test_plan_ends_with_the_negative_check_then_releases_everything() -> None:
    """End the plan with the negative check, then release everything.

    The teardown is compiled in, not a cleanup list the caller has to run, and
    the negative check comes before it: deleting the remote copy has to happen
    while the edge still knows the function, or it answers 404.
    """
    ids = _ids()

    assert ids[-6:] == [
        "014.release-word-stats-java-on-the-edge",
        "015.release-word-stats-java-on-the-cloud",
        "016.release-edge-control-plane",
        "017.release-cloud-control-plane",
        "018.release-local-registry",
        "019.release-compose-endpoints-on-test-recording-host",
    ]
    assert ids.index("013.verify-word-stats-java-has-no-local-fallback") < ids.index(
        "014.release-word-stats-java-on-the-edge"
    )


def test_offload_scenario_file_parses() -> None:
    import yaml

    payload = yaml.safe_load(
        (
            discover_tool_root() / "scenarios/edge-cloud-offload-contract.yaml"
        ).read_text()
    )
    config = ScenarioConfig.model_validate(payload)
    assert config.workflow == "offload"
    assert config.functions == ["word-stats-java"]


def test_both_control_planes_run_the_jar_built_in_the_stage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, control_plane_dir: Path
) -> None:
    """The host builds in the stage, so the processes it starts run from there."""
    from nanolab.plans import offload
    from nanolab.tasks.resource_tasks import resource_of

    spawned: list[dict] = []

    def process(**kwargs):
        spawned.append(kwargs)
        return resource_of(kwargs["title"], lambda _i: None, lambda _i, _v: None)

    monkeypatch.setattr(offload, "control_plane_process", process)
    stage = tmp_path / "run/staged-source"
    expected = stage / control_plane_dir / "build/libs/app.jar"
    workflow = build_offload_plan(
        _scenario(), _bindings(), repo_root=NANOFAAS_ROOT, build_root=stage
    )
    workflow.compile()

    jar = str(expected)
    assert len(spawned) == 2
    assert all(call["cwd"] == stage and jar in call["argv"] for call in spawned)


def test_a_function_image_is_built_before_it_is_pushed() -> None:
    """Compiling a function leaves no image; pushing it then has nothing to send."""
    names = [task_id.partition(".")[2] for task_id in _ids()]
    push = next(i for i, name in enumerate(names) if name.startswith("push-image"))

    assert names[push - 2 : push] == [
        "build-application-artifact-word-stats-java-on-the-cloud",
        "build-image-word-stats-java-on-the-cloud",
    ]


def test_the_edge_runs_its_own_replica_beside_the_cloud_one() -> None:
    """A fallback must be able to answer, or refusing one would prove nothing."""
    from nanolab.plans.offload import _cloud_argv, _edge_argv

    cloud, edge = _cloud_argv(Path("app.jar")), _edge_argv(Path("app.jar"))
    managed = {arg for arg in cloud if "container-local" in arg}

    assert managed and managed <= set(edge)
    # Both servers share one Docker daemon, where names must not collide.
    assert "--nanofaas.container-local.namespace=edge" in edge
    assert not any("namespace" in arg for arg in cloud)
