"""The independently executable physical service-calibration workflow."""

from pathlib import Path

from sonata_engine import Steps, Workflow

from nanolab.config import EnvironmentConfig, ScenarioConfig
from nanolab.plans.one_shot_common import (
    add_one_shot_platforms,
    one_shot_preflight,
)
from nanolab.tasks.one_shot.calibration import (
    MeasureServiceTask,
    PublishCalibrationTask,
    ValidateCapacityTask,
    ValidateTraceCapacityTask,
    WarmupTask,
)
from nanolab.workspace.paths import default_tool_paths


def build_one_shot_calibration_plan(
    config: ScenarioConfig,
    environment: EnvironmentConfig,
    *,
    run_dir: Path,
    repo_root: Path | None = None,
) -> Workflow:
    """Compile explicit resources, preflight, physical measurements and publication."""
    if config.workflow != "one-shot-calibration" or config.one_shot is None:
        raise ValueError("calibration plan requires a one-shot-calibration scenario")
    workflow = Workflow("one-shot-calibration")
    topology = add_one_shot_platforms(
        workflow,
        config,
        environment,
        run_dir=run_dir,
        repo_root=repo_root or default_tool_paths().nanofaas_root,
    )
    clock, preflight = one_shot_preflight(topology, config.one_shot, run_dir)
    measure = MeasureServiceTask(topology, config.one_shot, run_dir, clock=clock)
    capacity = ValidateCapacityTask(topology, config.one_shot, run_dir, clock=clock)
    workflow.add(
        Steps(
            title="Independent one-shot service calibration",
            steps=(
                preflight,
                WarmupTask(topology, config.one_shot, run_dir, clock=clock),
                measure,
                capacity,
                *(
                    (
                        ValidateTraceCapacityTask(
                            topology, config.one_shot, run_dir, clock=clock
                        ),
                    )
                    if config.one_shot.purpose == "scientific-experiment"
                    and len(config.one_shot.functions) == 5
                    and len(config.one_shot.nodes) == 6
                    else ()
                ),
                PublishCalibrationTask(topology, config.one_shot, run_dir, clock=clock),
            ),
        ),
        requires=(*topology.requires, clock),
    )
    return workflow
