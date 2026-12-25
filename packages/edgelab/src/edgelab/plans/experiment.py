"""Sequential isolated baseline/ORACLE/EWMA comparisons on identical resources."""

from __future__ import annotations

import random
from pathlib import Path

from nanolab.api import default_tool_paths, resolve_function_definition
from sonata_engine import Steps, Workflow

from edgelab.config import OneShotEnvironment, OneShotScenario
from edgelab.config.settings import TimingCell
from edgelab.one_shot.campaign import read_campaign_binding
from edgelab.one_shot.profiles import CalibrationProfiles, validate_trace_capacity
from edgelab.one_shot.supervision import CampaignSupervision
from edgelab.plans.common import (
    add_one_shot_platforms,
    one_shot_preflight,
)
from edgelab.tasks.experiment import (
    CollectEvidenceTask,
    EvaluateOneShotTask,
    FreezeManifestTask,
    RunOneShotLoadTask,
    UploadForecastTask,
    evidence_collector_resource,
    read_qualification,
    verify_qualified_load,
)
from edgelab.tasks.qualification import read_profile
from edgelab.tasks.trace import experiment_trace


def build_one_shot_experiment_plan(
    config: OneShotScenario,
    environment: OneShotEnvironment,
    *,
    run_dir: Path,
    repo_root: Path | None = None,
    supervision: CampaignSupervision | None = None,
) -> Workflow:
    """Validate immutable prerequisites before composing any owned VM or load."""
    if (
        config.workflow != "one-shot-experiment"
        or config.one_shot is None
        or config.one_shot.experiment is None
    ):
        raise ValueError("experiment requires its dedicated one-shot configuration")
    settings = config.one_shot
    experiment = settings.experiment
    if experiment is None:
        raise ValueError("experiment settings are required")
    profile, qualification = read_profile(settings), read_qualification(settings)
    source = repo_root or default_tool_paths().nanofaas_root
    aliases = {
        key: resolve_function_definition(key, source).family for key in config.functions
    }
    edges = [node.id for node in settings.nodes if node.kind == "edge"]
    binding = read_campaign_binding(settings)
    trace = (
        binding["trace"]
        if binding
        else experiment_trace(
            settings, period=qualification.period_seconds, aliases=aliases
        )
    )
    if isinstance(profile, CalibrationProfiles):
        verify_qualified_load(trace, qualification, aliases=aliases)
        validate_trace_capacity(trace, profile, settings)
    else:
        maximum = max(
            sum(
                sum(rates.values())
                for rates in TimingCell.model_validate(cell["cell"]).rates.values()
            )
            for cell in qualification.matrix
        )
        if any(
            sum(sum(rates.values()) for rates in window.values()) > maximum
            for window in trace.windows
        ):
            raise ValueError(
                "experiment load exceeds the independently qualified matrix"
            )
    workflow = Workflow("one-shot-experiment")
    for repetition in range(experiment.repetitions):
        modes = (
            binding["block"]["modes"].copy()
            if binding
            else ["baseline", "oracle", "ewma"]
        )
        if binding is None:
            # Reproducible mode order, not a security-sensitive random choice.
            random.Random(settings.seed + repetition).shuffle(modes)  # nosec B311
        for mode in modes:
            directory = run_dir / f"rep-{repetition}-{mode}"
            topology = add_one_shot_platforms(
                workflow,
                config,
                environment,
                run_dir=directory,
                repo_root=source,
                forecast_provider="EWMA" if mode == "ewma" else "ORACLE",
                terminal_queueing=True,
                baseline=mode == "baseline",
                supervision=supervision,
            )
            clock, preflight = one_shot_preflight(
                topology,
                config.one_shot,
                directory,
                measured=(
                    trace.nodes
                    if settings.purpose == "scientific-experiment"
                    else edges
                ),
            )
            requires = (*topology.requires, clock)
            freeze = FreezeManifestTask(
                topology,
                settings,
                profile,
                qualification,
                trace,
                mode=mode,
                repetition=repetition,
                modes=modes,
                clock=clock,
                run_dir=directory,
            )
            workflow.add(
                Steps(
                    title=f"Verify and freeze {mode} comparison",
                    steps=(preflight, freeze),
                ),
                requires=requires,
            )
            workflow.add(UploadForecastTask(freeze), requires=requires)
            # The margin these runs had while they also owned the VM sampler.
            sampled = settings.strict_memory and len(settings.functions) > 1
            assert topology.platform is not None  # nosec B101 - builder supplies platform
            generator = topology.platform.loadgen(
                run_dir=directory,
                vus=experiment.generator_vus,
                duration=len(trace.windows) * trace.period_seconds
                + (
                    max(experiment.warmup_seconds, 2 * trace.period_seconds)
                    if settings.purpose == "scientific-experiment"
                    else 0
                )
                + (65 if sampled else 25),
            )
            collector = evidence_collector_resource(freeze, generator)
            workflow.add(
                RunOneShotLoadTask(freeze, generator, collector),
                requires=(*requires, generator, collector),
            )
            workflow.add(
                Steps(
                    title=f"Evaluate {mode} evidence",
                    steps=(CollectEvidenceTask(freeze), EvaluateOneShotTask()),
                ),
                requires=requires,
            )
    return workflow
