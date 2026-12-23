"""Offline presentation sidecar: real renderers, engine events and saved plans.

The saved corpus covers compiled top-level rows, not all runtime expansions.
Known regressions deliberately fail rather than being hidden behind xfail.
"""

from __future__ import annotations

import gzip
import json
import re
from io import StringIO
from pathlib import Path

import pytest
from rich.cells import cell_len
from rich.console import Console
from sonata_engine import Steps, TaskDefinition, Workflow
from sonata_engine.workflow.context import bind_workflow_sink
from sonata_engine.workflow.event_builders import build_task_event

from nanolab.tasks.resource_tasks import call, resource_of
from nanolab.tui.app import NanofaasTUI
from nanolab.tui.event_aggregator import WorkflowEventAggregator
from nanolab.tui.presentation import step_title
from nanolab.tui.workflow import TuiWorkflowSink, WorkflowDashboard, WorkflowStepState

_BASELINE = (
    Path(__file__).resolve().parents[3]
    / "docs/testing/evolution-20261223/baseline-plans.jsonl.gz"
)
# Reviewed English imperative verbs, not inferred from the formatter's output.
_VERBS = frozenset(
    [
        "Acquire",
        "Archive",
        "Assemble",
        "Bootstrap",
        "Build",
        "Burst",
        "Calibrate",
        "Capture",
        "Check",
        "Clear",
        "Collect",
        "Create",
        "Fetch",
        "Forward",
        "Freeze",
        "Inspect",
        "Install",
        "Invoke",
        "List",
        "Load",
        "Measure",
        "Own",
        "Patch",
        "Pin",
        "Prepare",
        "Provision",
        "Publish",
        "Push",
        "Qualify",
        "Read",
        "Record",
        "Recover",
        "Refuse",
        "Reject",
        "Release",
        "Replace",
        "Replay",
        "Run",
        "Scale",
        "Stage",
        "Sync",
        "Update",
        "Validate",
        "Verify",
    ]
)
# Proper technology names, acronyms, and the named B6 protocol retain their case.
# Ordinary verbs such as Build and Publish are intentionally NOT exceptions.
_CAPITALIZED_OBJECTS = frozenset(
    [
        "API",
        "B6",
        "CLI",
        "Compose",
        "Docker",
        "HTTP",
        "Helm",
        "IDs",
        "Kubernetes",
        "Minikube",
        "VM",
    ]
)


def _console(width=120):
    return Console(file=StringIO(), record=True, width=width, color_system=None)


def _render(dashboard, width=120):
    console = _console(width)
    console.print(dashboard.render())
    return console.export_text()


def _preview(workflow, width=120):
    console = _console(width)
    app = NanofaasTUI(console=console, input_stream=StringIO())
    app._render_plan(title="Inspect plan", workflow=workflow)
    return console.export_text()


def _walk(phases):
    for phase in phases:
        yield phase
        yield from _walk(phase.children)


def _definitions(workflow):
    return [TaskDefinition(t.task_id, t.task.title) for t in workflow.compile().tasks]


@pytest.fixture(scope="module")
def baseline_tasks():
    # Missing/malformed evidence fails explicitly; never silently skip the audit.
    records = [
        json.loads(line)
        for line in gzip.decompress(_BASELINE.read_bytes()).decode().splitlines()
    ]
    tasks = [task for record in records for task in record.get("tasks", [])]
    assert tasks and any(task["kind"] == "release" for task in tasks)
    assert any(task["type"].endswith(".Steps") for task in tasks)
    return tasks


@pytest.mark.parametrize("rule", ["imperative", "sentence_case", "period", "ordinal"])
def test_compiled_baseline_display_title_policy(baseline_tasks, rule):
    violations = set()
    for task in baseline_tasks:
        title = step_title(task["title"])
        words = title.split()
        valid = {
            "imperative": len(words) >= 2 and words[0] in _VERBS,
            "sentence_case": bool(title)
            and title[0].isupper()
            and all(
                not word[0].isupper() or word in _CAPITALIZED_OBJECTS
                for word in words[1:]
            ),
            "period": not title.endswith("."),
            "ordinal": re.match(r"^\s*\d+[.)]\s*", title) is None,
        }[rule]
        if not valid:
            violations.add(title)
    assert not violations, f"{rule}: {len(violations)} titles\n" + "\n".join(
        sorted(violations)
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  001. collect metrics. ", "Collect metrics"),
        ("02) Run k6.", "Run k6"),
        ("Control-plane contract", "Verify control-plane contract"),
        ("Control-plane info", "Read control-plane information"),
        ("Independent one-shot service calibration", "Calibrate one-shot services"),
        ("Owned contract capture network", "Create owned contract capture network"),
        ("Preflight selected host Minikube", "Check selected host Minikube"),
        ("Runtime config snapshot", "Read runtime configuration"),
        ("Replicas of word-stats-java", "Read replicas of word-stats-java"),
        ("prerequisite control-plane", "Prepare prerequisites for control-plane"),
        ("toolchain control-plane", "Inspect toolchain for control-plane"),
        ("Read HTTP API v1.2", "Read HTTP API v1.2"),
        ("009. Read [red]x[/red].", "Read [red]x[/red]"),
    ],
)
def test_preview_dashboard_nested_and_log_titles_agree(raw, expected):
    workflow = Workflow(workflow_id="presentation")
    workflow.add(call(raw, lambda _: None))
    definitions = _definitions(workflow)
    aggregator = WorkflowEventAggregator(planned_steps=definitions)
    task_id = definitions[0].task_id
    aggregator.handle_event(
        build_task_event(kind="task.passed", task_id=task_id, title=raw)
    )
    aggregator.handle_event(
        build_task_event(
            kind="task.passed",
            task_id=f"{task_id}/child",
            parent_task_id=task_id,
            title=raw,
        )
    )
    dashboard = WorkflowDashboard(title="Inspect run", aggregator=aggregator)
    assert expected in _preview(workflow)
    for step in (dashboard.steps[0], dashboard.steps[0].children[0]):
        assert dashboard._format_step_label(step).plain == (f"✓ {expected}")
        assert step.label == raw
    assert aggregator.snapshot().logs == [f"[ok] {expected}"] * 2
    assert definitions[0].title == raw
    assert aggregator.snapshot().phases[0].task_id == task_id
    assert step_title(expected) == expected


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        ("prerequisite", "Prepare prerequisites for control-plane"),
        ("toolchain", "Inspect toolchain for control-plane"),
    ],
)
def test_observed_heap_dynamic_title_preserves_raw_child_identity(prefix, expected):
    parent_id = "002.build-all-images-before-deploying-or-measuring"
    child_id = f"{parent_id}/{prefix}-control-plane"
    raw_title = f"{prefix} control-plane"
    aggregator = WorkflowEventAggregator(
        planned_steps=[TaskDefinition(parent_id, "Build all images")]
    )
    aggregator.handle_event(
        build_task_event(
            kind="task.started",
            task_id=child_id,
            parent_task_id=parent_id,
            title=raw_title,
        )
    )
    child = aggregator.snapshot().phases[0].children[0]
    assert (child.task_id, child.parent_task_id, child.label) == (
        child_id,
        parent_id,
        raw_title,
    )
    assert aggregator.snapshot().logs == [f"[step] {expected}"]
    dashboard = WorkflowDashboard(title="Heap analysis", aggregator=aggregator)
    shown = dashboard._format_step_label(dashboard.steps[0].children[0]).plain
    assert shown == f"● {expected}"


@pytest.mark.parametrize("width", [20, 40, 80, 120])
@pytest.mark.parametrize("show_logs", [False, True])
def test_real_composite_cleanup_and_dynamic_rows_render_at_terminal_width(
    width,
    show_logs,
):
    released = []
    resource = resource_of(
        "Acquire fixture",
        lambda _: "owned",
        lambda _i, value: released.append(value),
    )
    workflow = Workflow(workflow_id="presentation")
    workflow.add(
        Steps(
            title="001. Run probes.",
            steps=(
                call("002) Read [red]x[/red].", lambda _: None),
                call("003. Collect metrics.", lambda _: None),
                call("004. Collect metrics.", lambda _: None),
            ),
        ),
        requires=(resource,),
    )
    definitions = _definitions(workflow)
    aggregator = WorkflowEventAggregator(planned_steps=definitions)
    with bind_workflow_sink(TuiWorkflowSink(aggregator)):
        workflow.run()
    # Runtime-only top-level work must not steal a compiled row with the same title.
    aggregator.handle_event(
        build_task_event(
            kind="task.skipped",
            task_id="dynamic",
            title="005. Collect metrics.",
        )
    )
    aggregator.finish()
    snapshot = aggregator.snapshot()
    assert released == ["owned"]
    assert [p.task_id for p in snapshot.phases[:-1]] == [d.task_id for d in definitions]
    assert [p.status for p in snapshot.phases] == [
        "success",
        "success",
        "success",
        "skipped",
    ]
    children = snapshot.phases[1].children
    assert len(children) == 3 and len({c.task_id for c in children}) == 3
    assert all(p.finished_at is not None for p in _walk(snapshot.phases))
    assert snapshot.logs.count("[ok] Collect metrics") == 2
    assert "[ok] Release fixture" in snapshot.logs
    dashboard = WorkflowDashboard(title="Inspect run", aggregator=aggregator)
    if not show_logs:
        dashboard.toggle_logs()
    for output in (_preview(workflow, width), _render(dashboard, width)):
        assert output.strip()
        assert all(cell_len(line) <= width for line in output.splitlines())
        assert "\\[" not in output
        assert "[bold]" not in output and "[dim]" not in output
        assert "001." not in output and "003." not in output
        assert "Waiting for workflow steps" not in output
    wide = _render(dashboard, 240)
    assert "Read [red]x[/red]" in wide
    assert "Release fixture" in wide and "Collect metrics" in wide


@pytest.mark.parametrize("terminal", ["task.passed", "task.failed", "task.skipped"])
def test_reordered_repeated_rows_and_interrupted_descendants_finish(terminal):
    definitions = [
        TaskDefinition("001.first", "001. Collect metrics."),
        TaskDefinition("002.second", "002. Collect metrics."),
        TaskDefinition("003.cleanup", "Release fixture"),
    ]
    aggregator = WorkflowEventAggregator(planned_steps=definitions)
    for task_id in ("002.second", "001.first"):
        aggregator.handle_event(
            build_task_event(
                kind=terminal,
                task_id=task_id,
                title="099. Read measured metrics.",
            )
        )
    aggregator.handle_event(
        build_task_event(
            kind="task.started",
            task_id="dynamic",
            title="004. Run probes.",
        )
    )
    for task_id, parent in (
        ("dynamic/child", "dynamic"),
        ("dynamic/child/leaf", "dynamic/child"),
    ):
        aggregator.handle_event(
            build_task_event(
                kind="task.started",
                task_id=task_id,
                parent_task_id=parent,
                title="005) Collect metrics.",
            )
        )
    aggregator.finish()
    snapshot = aggregator.snapshot()
    aggregator.finish()
    assert aggregator.snapshot() == snapshot  # finalization is idempotent
    status = {
        "task.passed": "success",
        "task.failed": "failed",
        "task.skipped": "skipped",
    }[terminal]
    assert [(p.task_id, p.status) for p in snapshot.phases[:3]] == [
        ("001.first", status),
        ("002.second", status),
        ("003.cleanup", "skipped"),
    ]
    assert [p.label for p in snapshot.phases[:3]] == [d.title for d in definitions]
    assert all(p.status == "cancelled" for p in _walk(snapshot.phases[3:]))
    assert all(p.finished_at is not None for p in _walk(snapshot.phases))
    dashboard = WorkflowDashboard(title="Inspect run", aggregator=aggregator)
    output = _render(dashboard, 240)
    assert "○" not in output and "●" not in output
    assert "Collect metrics" in output and "Release fixture" in output
    assert "099." not in output


@pytest.mark.parametrize(
    "detail", ["[/unmatched]", "[red]failure[/red]", "error :warning: token"]
)
@pytest.mark.parametrize("nested", [False, True])
def test_failed_event_details_are_literal_text(detail, nested):
    dashboard = WorkflowDashboard(
        title="Inspect run",
        planned_steps=[TaskDefinition("root", "Run probes")],
    )
    dashboard.apply_event(
        build_task_event(
            kind="task.failed",
            task_id="root/child" if nested else "root",
            parent_task_id="root" if nested else None,
            title="009. Check readiness.",
            detail=detail,
        )
    )
    dashboard.error_detail = detail
    dashboard.toggle_logs()
    step = dashboard.steps[0].children[0] if nested else dashboard.steps[0]
    for width in (20, 40, 120):
        assert "\\[" not in _render(dashboard, width)
    # Check the row itself: the separate error panel already uses literal Text.
    assert detail in dashboard._format_step_label(step).plain


def test_real_composite_failure_releases_resources_and_finishes_preview():
    released = []
    ran_after_failure = []
    resource = resource_of(
        "Acquire fixture",
        lambda _: "owned",
        lambda _i, value: released.append(value),
    )

    def fail(_):
        raise RuntimeError("probe failed")

    workflow = Workflow(workflow_id="failed-presentation")
    workflow.add(
        Steps(
            title="001. Run probes.",
            steps=(
                call("002. Check readiness.", fail),
                call("003. Collect metrics.", lambda _: ran_after_failure.append(True)),
            ),
        ),
        requires=(resource,),
    )
    workflow.add(call("004. Write report.", lambda _: ran_after_failure.append(True)))
    definitions = _definitions(workflow)
    aggregator = WorkflowEventAggregator(planned_steps=definitions)
    with (
        bind_workflow_sink(TuiWorkflowSink(aggregator)),
        pytest.raises(RuntimeError, match="probe failed"),
    ):
        workflow.run()
    aggregator.finish()
    assert released == ["owned"] and ran_after_failure == []
    snapshot = aggregator.snapshot()
    assert [(p.task_id, p.label) for p in snapshot.phases] == [
        (d.task_id, d.title) for d in definitions
    ]
    by_label = {p.label: p for p in snapshot.phases}
    assert by_label["001. Run probes."].status == "failed"
    assert by_label["001. Run probes."].children[0].status == "failed"
    assert by_label["Release fixture"].status == "success"
    assert by_label["004. Write report."].status == "skipped"
    assert all(p.finished_at is not None for p in _walk(snapshot.phases))
    dashboard = WorkflowDashboard(title="Inspect failure", aggregator=aggregator)
    for width in (20, 40, 120):
        output = _render(dashboard, width)
        assert "○" not in output and "●" not in output
    assert "[fail] Check readiness (probe failed)" in snapshot.logs


def test_cleanup_generated_from_action_title_uses_sentence_case():
    resource = resource_of(
        "Build frozen artifacts", lambda _: None, lambda _i, _v: None
    )
    workflow = Workflow(workflow_id="cleanup-presentation")
    workflow.add(call("Inspect artifacts", lambda _: None), requires=(resource,))
    assert "Release build frozen artifacts" in _preview(workflow)


def test_dashboard_literal_title_is_not_rich_markup():
    dashboard = WorkflowDashboard(title="Inspect run")
    step = WorkflowStepState(label="001. Read [/unmatched].")
    assert dashboard._format_step_label(step).plain == ("○ Read [/unmatched]")
