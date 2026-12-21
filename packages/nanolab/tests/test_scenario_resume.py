"""Replay a real Sonata graph without contacting a daemon."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from sonata_engine import Selection, Task, TaskInputs, TaskOutcome, Workflow
from sonata_tasks.docker import DockerBuildTask
from sonata_tasks.execution.models import TaskResult

from nanolab.runner import RunInputError, _run_selected_workflow
from nanolab.tasks.platform import VerifiedImageBuild


def test_resume_rechecks_live_image_and_repeats_measurement(tmp_path: Path) -> None:
    executor = Mock()
    image = "local/control-plane:e2e-abc"
    built = []
    measurements = []
    current = "sha256:" + "a" * 64

    def execute(spec):
        if "build" in spec.argv:
            built.append(image)
        return TaskResult("docker", "passed", 0, stdout=current)

    executor.run.side_effect = execute

    class Measure(Task[None]):
        title = "Run the load test"
        idempotent = True

        def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
            measurements.append(1)
            if len(measurements) == 1:
                raise RuntimeError("interrupted")
            return TaskOutcome()

    def attempt(resume: bool) -> None:
        workflow = Workflow(workflow_id="test")
        build = DockerBuildTask(
            image=image, dockerfile="Dockerfile", context=".", executor=executor
        )
        workflow.add(VerifiedImageBuild(build, image, "source"))
        workflow.add(Measure())
        _run_selected_workflow(
            workflow,
            selection=Selection(),
            observers=(),
            journal_path=tmp_path / "workflow.jsonl",
            resume=resume,
        )

    with pytest.raises(RuntimeError, match="interrupted"):
        attempt(False)
    attempt(True)
    assert len(built) == 1
    current = "sha256:" + "b" * 64
    attempt(True)
    assert len(built) == 2
    assert len(measurements) == 3
    with pytest.raises(RunInputError):
        attempt(False)


def test_attempt_policy_covers_the_scenario_catalog(tmp_path: Path) -> None:
    from typing import get_args

    from nanolab.config.scenario import ScenarioConfig, WorkflowName
    from nanolab.runner import requires_full_attempt

    policy = {
        name: requires_full_attempt(ScenarioConfig.model_construct(workflow=name))
        for name in get_args(WorkflowName)
        if name != "release"
    }
    assert {name for name, fresh in policy.items() if not fresh} == {
        "validate",
        "loadtest",
        "cli",
        "offload",
        "offload-loadtest",
    }
    assert {name for name, fresh in policy.items() if fresh} == {
        "module-cost",
        "idle-reactivation",
        "one-shot-calibration",
        "one-shot-experiment",
        "one-shot-qualification",
        "contract",
        "heap-analysis",
        "soak",
    }
    profile = tmp_path / "multiarch.yaml"
    profile.write_text("registry: {platforms: [linux/amd64, linux/arm64]}\n")
    scenario = ScenarioConfig.model_construct(
        workflow="validate", recipe_profile=profile
    )
    assert requires_full_attempt(scenario)
