"""Plan or run a calibration, a qualification or an experiment."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Generator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from nanolab.api import (
    default_tool_paths,
    git_provenance,
    telegram_observer_from_environment,
)
from nanolab.api.presentation import ConsoleProgressSink
from sonata_engine import (
    JournalConfig,
    Selection,
    SelectionError,
    Workflow,
    WorkflowEvent,
)
from sonata_engine.workflow.context import bind_workflow_sink

from edgelab.config import OneShotEnvironment, OneShotScenario
from edgelab.config.inputs import load_environment, load_scenario
from edgelab.one_shot.report import render_campaign
from edgelab.one_shot.supervision import (
    CampaignInterruptedError,
    CampaignSupervision,
)
from edgelab.one_shot.views import select_presentation
from edgelab.plans import build_workflow


class _TaskRecords(ConsoleProgressSink):
    """Collect the task timings whatever the display, then pass events on."""

    def __init__(self, following: Any) -> None:
        super().__init__(write=lambda _line: None)
        self.following = following

    def emit(self, event: WorkflowEvent) -> None:
        super().emit(event)
        self.following.emit(event)

    @contextmanager
    def status(self, label: str) -> Generator[None, None, None]:
        with self.following.status(label):
            yield


def _parse(
    name: str, argv: list[str]
) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = argparse.ArgumentParser(prog=f"edgelab {name}", allow_abbrev=False)
    parser.add_argument("scenario", type=Path, help="preset name or file")
    parser.add_argument("--environment", type=Path, help="preset name or file")
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--only")
    parser.add_argument("--from", dest="start")
    parser.add_argument("--until")
    if name == "run":
        parser.add_argument(
            "--display", choices=("console", "tui", "json", "none"), default="console"
        )
        parser.add_argument("--archive", type=Path, help="copy the finished run here")
    return parser, parser.parse_args(argv)


def _build(
    options: argparse.Namespace,
    run_dir: Path | None,
    supervision: CampaignSupervision | None = None,
) -> tuple[OneShotScenario, OneShotEnvironment, Workflow, Selection]:
    scenario = load_scenario(options.scenario)
    environment = load_environment(options.environment)
    if environment.provider != "multipass":
        raise ValueError(
            f"{scenario.workflow} requires a multipass environment, "
            f"not {environment.provider}"
        )
    selection = Selection(only=options.only, start=options.start, until=options.until)
    workflow = build_workflow(
        scenario,
        environment,
        root=default_tool_paths().nanofaas_root,
        run_dir=run_dir,
        supervision=supervision,
    )
    return scenario, environment, workflow, selection


def plan(argv: list[str]) -> None:
    """Print the steps a run would take; nothing is acquired or written."""
    parser, options = _parse("plan", argv)
    try:
        _, _, workflow, selection = _build(options, None)
        compiled = workflow.compile(select=selection)
    except (FileNotFoundError, SelectionError, ValueError) as error:
        parser.error(str(error))
    for unit in compiled.tasks:
        print(f"{unit.task_id}  {unit.task.title}")


def run(argv: list[str]) -> None:
    """Run a scenario under supervision; its report is written even if it fails."""
    parser, options = _parse("run", argv)
    paths = default_tool_paths()
    run_dir = options.run_dir or paths.runs_dir / f"one-shot-{uuid4().hex}"
    journal = run_dir / "workflow.jsonl"
    if journal.exists():
        parser.error("Existing workflow journal. Choose a fresh --run-dir")
    try:
        supervision = CampaignSupervision(
            run_dir,
            archive=options.archive,
            presentation_factory=lambda fail: select_presentation(
                options.display, on_failure=fail, title=options.scenario.stem
            ),
        )
        scenario, environment, workflow, selection = _build(
            options, run_dir, supervision
        )
        workflow.compile(select=selection)
    except (FileExistsError, FileNotFoundError, SelectionError, ValueError) as error:
        parser.error(str(error))
    records = _TaskRecords(supervision)
    started = datetime.now(UTC)
    provenance = git_provenance(paths.nanofaas_root)

    def record(status: str, error: str | None) -> None:
        metadata = {
            "schema_version": 1,
            "status": status,
            "error": error,
            "started_at": started.isoformat(),
            "ended_at": datetime.now(UTC).isoformat(),
            **provenance,
            "scenario": {
                "source": str(options.scenario),
                "config": scenario.model_dump(mode="json", by_alias=True),
            },
            "environment": {
                "source": str(options.environment),
                "config": environment.model_dump(mode="json", by_alias=True),
            },
            "tasks": records.records,
        }
        (run_dir / "run-metadata.json").write_text(json.dumps(metadata, indent=2))

    observer = telegram_observer_from_environment(options.scenario.name)

    def execute() -> None:
        completed = False
        try:
            with bind_workflow_sink(records):
                workflow.run(
                    select=selection,
                    observers=(observer,) if observer is not None else (),
                    journal=JournalConfig(journal),
                )
            completed = True
        except BaseException as error:
            # Best effort: a metadata write that fails must not mask the error.
            with suppress(OSError):
                record("failed", str(error))
            raise
        finally:
            if scenario.workflow == "one-shot-experiment":
                # Report failures must not mask the original workflow error.
                try:
                    render_campaign(run_dir, workflow_completed=completed)
                except Exception as error:
                    print(f"one-shot report unavailable: {error}", file=sys.stderr)
        record("passed", None)

    run_dir.mkdir(parents=True, exist_ok=True)
    try:
        supervision.run(execute)
    except CampaignInterruptedError as error:
        raise SystemExit(error.exit_code) from error
