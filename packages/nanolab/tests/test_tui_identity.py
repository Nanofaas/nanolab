"""Presentation must not determine which execution a terminal event finishes."""

import pytest
from sonata_engine import TaskDefinition
from sonata_engine.workflow.event_builders import build_task_event

from nanolab.tui.event_aggregator import WorkflowEventAggregator
from nanolab.tui.workflow import WorkflowDashboard, WorkflowStepState


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        ("task.passed", "success"),
        ("task.failed", "failed"),
        ("task.skipped", "skipped"),
    ],
)
def test_identified_preview_handles_reordered_repeated_and_renamed_titles(kind, status):
    aggregator = WorkflowEventAggregator(
        planned_steps=[
            TaskDefinition("001.a", "Run k6"),
            TaskDefinition("002.b", "Run k6"),
        ]
    )
    for task_id in ("002.b", "001.a"):
        aggregator.handle_event(
            build_task_event(kind=kind, task_id=task_id, title="Run measured load")
        )
    phases = aggregator.snapshot().phases
    assert [(p.task_id, p.status) for p in phases] == [
        ("001.a", status),
        ("002.b", status),
    ]
    assert [p.label for p in phases] == ["Run k6", "Run k6"]
    assert all(p.finished_at is not None for p in phases)


def test_dynamic_step_does_not_consume_an_identified_preview_slot():
    aggregator = WorkflowEventAggregator(
        planned_steps=[TaskDefinition("001.expected", "Collect metrics")]
    )
    aggregator.handle_event(
        build_task_event(kind="task.passed", task_id="dynamic", title="Collect metrics")
    )
    phases = aggregator.snapshot().phases
    assert [(p.task_id, p.status) for p in phases] == [
        ("001.expected", "pending"),
        ("dynamic", "success"),
    ]


def test_child_event_can_use_the_identified_parent_before_its_start_event():
    aggregator = WorkflowEventAggregator(
        planned_steps=[TaskDefinition("001.parent", "Run validation")]
    )
    aggregator.handle_event(
        build_task_event(
            kind="task.skipped",
            task_id="001.parent/probe",
            parent_task_id="001.parent",
            title="Check readiness",
        )
    )
    children = aggregator.snapshot().phases[0].children
    assert [(p.task_id, p.status) for p in children] == [
        ("001.parent/probe", "skipped")
    ]


def test_dashboard_hides_ordinals_without_changing_the_step_label():
    dashboard = WorkflowDashboard(title="Run validation")
    step = WorkflowStepState(label="001. Collect metrics")
    shown = dashboard._format_step_label(step, index=7)
    assert "001." not in shown
    assert "7." not in shown
    assert "Collect metrics" in shown
    assert step.label == "001. Collect metrics"


def test_finalization_leaves_no_waiting_rows_or_children():
    aggregator = WorkflowEventAggregator(
        planned_steps=[
            TaskDefinition("001.a", "Run load"),
            TaskDefinition("002.b", "Collect metrics"),
        ]
    )
    aggregator.handle_event(
        build_task_event(kind="task.started", task_id="001.a", title="Run load")
    )
    aggregator.handle_event(
        build_task_event(
            kind="task.started",
            task_id="001.a/probe",
            parent_task_id="001.a",
            title="Sample metrics",
        )
    )
    aggregator.finish()
    phases = aggregator.snapshot().phases
    assert [p.status for p in phases] == ["cancelled", "skipped"]
    assert phases[0].children[0].status == "cancelled"
    assert all(p.finished_at is not None for p in [*phases, *phases[0].children])


def test_duplicate_ids_are_rejected_but_duplicate_titles_are_supported():
    with pytest.raises(ValueError, match="duplicate planned task ID"):
        WorkflowEventAggregator(planned_steps=[TaskDefinition("same", "Run load")] * 2)
