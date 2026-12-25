"""Independent measured timing workflow consuming an immutable service profile."""

from pathlib import Path

from nanolab.api import default_tool_paths
from sonata_engine import Steps, Workflow

from edgelab.config import OneShotEnvironment, OneShotScenario
from edgelab.one_shot.profiles import CalibrationProfiles, synchronized_timing_trace
from edgelab.one_shot.supervision import CampaignSupervision
from edgelab.plans.common import (
    add_one_shot_platforms,
    one_shot_preflight,
)
from edgelab.tasks.qualification import QualifyTimingTask, read_profile


def build_one_shot_qualification_plan(
    config: OneShotScenario,
    environment: OneShotEnvironment,
    *,
    run_dir: Path,
    repo_root: Path | None = None,
    supervision: CampaignSupervision | None = None,
) -> Workflow:
    """Verify prerequisite bytes first, then compose deployed preflight and timing."""
    if config.workflow != "one-shot-qualification" or config.one_shot is None:
        raise ValueError("qualification requires its dedicated one-shot scenario")
    if config.one_shot.timing is None:
        raise ValueError(
            "qualification requires explicit period candidates and timing matrix"
        )
    profile = read_profile(config.one_shot)

    if (
        isinstance(profile, CalibrationProfiles)
        and profile.concurrent_capacities is not None
    ):
        synchronized_timing_trace(config.one_shot, profile)
    workflow = Workflow("one-shot-qualification")
    topology = add_one_shot_platforms(
        workflow,
        config,
        environment,
        run_dir=run_dir,
        repo_root=repo_root or default_tool_paths().nanofaas_root,
        supervision=supervision,
    )
    clock, preflight = one_shot_preflight(topology, config.one_shot, run_dir)
    workflow.add(
        Steps(
            title="Independent one-shot timing qualification",
            steps=(
                preflight,
                QualifyTimingTask(
                    topology, config.one_shot, profile, clock=clock, run_dir=run_dir
                ),
            ),
        ),
        requires=(*topology.requires, clock),
    )
    return workflow
