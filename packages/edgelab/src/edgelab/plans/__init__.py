"""Choose and build the plan of an experiment workflow."""

from __future__ import annotations

import shutil
import tempfile
import weakref
from functools import partial
from pathlib import Path

from sonata_engine import Workflow

from edgelab.config import OneShotEnvironment, OneShotScenario
from edgelab.config.settings import queue_category
from edgelab.one_shot.infrastructure import PLANNING
from edgelab.one_shot.supervision import CampaignSupervision
from edgelab.tasks.artifacts import fingerprint_document


def _with_queue_logger(scenario: OneShotScenario, root: Path) -> OneShotScenario:
    """Name the queue's logger, which depends on the selected server."""
    logs = scenario.one_shot.observability.logs if scenario.one_shot else None
    if logs is None or not logs.enabled or logs.queue_logger is not None:
        return scenario
    scenario = scenario.model_copy(deep=True)
    assert scenario.one_shot is not None  # nosec B101 - copied above
    scenario.one_shot.observability.logs.queue_logger = queue_category(root)
    return scenario


def build_workflow(
    scenario: OneShotScenario,
    environment: OneShotEnvironment,
    *,
    root: Path,
    run_dir: Path | None,
    supervision: CampaignSupervision | None = None,
) -> Workflow:
    """Return the workflow that runs `scenario`; without `run_dir`, a dry plan.

    A dry plan composes against scratch, removed with the workflow, and never
    probes a host: an operator's runs stay untouched. `root` is the NanoFaaS
    checkout.
    """
    # The installation is part of a scientific calibration's identity: made here,
    # it would be refused after hours by the wheels that can qualify.
    scientific = scenario.workflow == "one-shot-qualification" or (
        scenario.one_shot is not None
        and scenario.one_shot.purpose == "scientific-experiment"
    )
    if run_dir is not None and scientific and fingerprint_document()["development"]:
        raise ValueError(
            "a development installation cannot qualify, nor run any stage of a "
            "scientific experiment: NanoLab runs from an editable source; "
            "install the built wheels and run every stage from there"
        )
    # The builders import the tasks they compose; a plain configuration check
    # should not pay for them.
    from edgelab.plans.calibration import build_one_shot_calibration_plan
    from edgelab.plans.experiment import build_one_shot_experiment_plan
    from edgelab.plans.qualification import build_one_shot_qualification_plan

    build = partial(
        {
            "one-shot-calibration": build_one_shot_calibration_plan,
            "one-shot-qualification": build_one_shot_qualification_plan,
            "one-shot-experiment": build_one_shot_experiment_plan,
        }[scenario.workflow],
        _with_queue_logger(scenario, root),
        environment,
        repo_root=root,
        supervision=supervision,
    )
    if run_dir is not None:
        return build(run_dir=run_dir)
    scratch = Path(tempfile.mkdtemp(prefix="edgelab-plan-"))
    planning = PLANNING.set(True)
    try:
        workflow = build(run_dir=scratch / "run")
    except BaseException:
        shutil.rmtree(scratch, ignore_errors=True)
        raise
    finally:
        PLANNING.reset(planning)
    weakref.finalize(workflow, shutil.rmtree, scratch, ignore_errors=True)
    return workflow
