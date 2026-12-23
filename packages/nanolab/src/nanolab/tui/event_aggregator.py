"""Fold a stream of workflow events into the phase tree and log tail a TUI renders."""

from __future__ import annotations

import time
from collections.abc import Sequence

from sonata_engine import TaskDefinition
from sonata_engine.workflow.events import WorkflowEvent

from nanolab.tui.models import (
    PhaseState,
    TuiPhaseSnapshot,
    TuiWorkflowSnapshot,
)
from nanolab.tui.presentation import step_title

_TERMINAL_EVENTS: dict[str, tuple[str, PhaseState]] = {
    "task.passed": ("[ok]", "success"),
    "task.failed": ("[fail]", "failed"),
    "task.skipped": ("[skip]", "skipped"),
}


class WorkflowEventAggregator:
    """Turn workflow events into phase snapshots and a bounded log tail.

    Events are matched to phases by task id, so a task's later
    ``task.passed``/``task.failed`` updates the phase its ``task.started``
    created rather than adding a new one. Phases named up front in
    ``planned_steps`` are pre-created and filled in as events arrive; anything
    the plan did not name is appended as an extra top-level phase or as a child
    of the phase its ``parent_task_id`` names.
    """

    def __init__(
        self,
        *,
        planned_steps: Sequence[str | TaskDefinition] | None = None,
        log_limit: int = 200,
    ) -> None:
        """Seed a phase per planned step and cap the retained log at ``log_limit``.

        Raises ``ValueError`` when ``log_limit`` is not positive.
        """
        if log_limit <= 0:
            raise ValueError("log_limit must be positive")
        self.log_limit = log_limit
        self._phases: list[TuiPhaseSnapshot] = []
        self._phase_by_task_id: dict[str, TuiPhaseSnapshot] = {}
        self._logs: list[str] = []
        self._show_logs = True
        self.add_planned_steps(planned_steps or [])

    def add_planned_steps(self, planned_steps: Sequence[str | TaskDefinition]) -> None:
        """Append plan rows without discarding earlier provisioning events or logs."""
        for step in planned_steps:
            phase = (
                TuiPhaseSnapshot(label=step)
                if isinstance(step, str)
                else TuiPhaseSnapshot(label=step.title, task_id=step.task_id)
            )
            if phase.task_id is not None:
                if phase.task_id in self._phase_by_task_id:
                    raise ValueError(f"duplicate planned task ID: {phase.task_id}")
                self._phase_by_task_id[phase.task_id] = phase
            self._phases.append(phase)

    def snapshot(self) -> TuiWorkflowSnapshot:
        """Return a detached copy of the phases, logs and log-visibility flag."""
        return TuiWorkflowSnapshot(
            phases=[self._clone_phase(phase) for phase in self._phases],
            logs=list(self._logs),
            show_logs=self._show_logs,
        )

    def toggle_logs(self) -> None:
        """Flip whether snapshots report the log pane as visible."""
        self._show_logs = not self._show_logs

    def finish(self) -> None:
        """Close unexecuted or interrupted rows when the enclosing workflow ends."""
        pending = list(self._phases)
        finished_at = time.time()
        while pending:
            phase = pending.pop()
            pending.extend(phase.children)
            if phase.status in {"pending", "running"}:
                phase.status = "skipped" if phase.status == "pending" else "cancelled"
                phase.finished_at = finished_at

    def append_log(self, message: str) -> None:
        """Append ``message`` to the log, dropping the oldest lines past the limit."""
        self._logs.append(message)
        if len(self._logs) > self.log_limit:
            self._logs = self._logs[-self.log_limit :]

    # The engine bus emits the single task vocabulary (started/passed/failed,
    # plus skipped and log.line); one aggregator reads it.
    def handle_event(self, event: WorkflowEvent) -> None:
        """Route one engine event to the phase and log updates it implies."""
        if event.kind == "log.line":
            self._handle_log_line(event)
            return
        if event.kind == "task.started":
            self._append_task_log(event, "[step]")
            phase = self._phase_for_event(event)
            if phase is not None:
                phase.status = "running"
                phase.started_at = phase.started_at or time.time()
            return
        terminal = _TERMINAL_EVENTS.get(event.kind)
        if terminal is not None:
            marker, state = terminal
            self._append_task_log(event, marker, with_detail=state != "skipped")
            phase = self._phase_for_event(event)
            if phase is not None:
                phase.status = state
                phase.finished_at = time.time()
                if event.detail:
                    phase.detail = event.detail

    def _handle_log_line(self, event: WorkflowEvent) -> None:
        if event.task_id:
            self._phase_for_event(event)
        prefix = "stderr │ " if event.stream == "stderr" else ""
        self.append_log(f"{prefix}{event.line}")

    def _append_task_log(
        self,
        event: WorkflowEvent,
        marker: str,
        *,
        with_detail: bool = True,
    ) -> None:
        title = step_title(event.title or event.task_id or "Task")
        self.append_log(
            f"{marker} {title}"
            + (f" ({event.detail})" if with_detail and event.detail else "")
        )

    def _clone_phase(self, phase: TuiPhaseSnapshot) -> TuiPhaseSnapshot:
        return TuiPhaseSnapshot(
            label=phase.label,
            task_id=phase.task_id,
            parent_task_id=phase.parent_task_id,
            status=phase.status,
            detail=phase.detail,
            started_at=phase.started_at,
            finished_at=phase.finished_at,
            children=[self._clone_phase(child) for child in phase.children],
        )

    def _phase_for_event(
        self,
        event: WorkflowEvent,
    ) -> TuiPhaseSnapshot | None:
        if event.parent_task_id:
            return self._child_phase_for_event(event)
        return self._top_level_phase_for_event(event)

    def _existing_phase_for_task(self, event: WorkflowEvent) -> TuiPhaseSnapshot | None:
        phase = self._phase_by_task_id.get(event.task_id or "")
        if phase is not None:
            self._sync_phase_metadata(
                phase, event.title or phase.label, event.task_id, event.detail
            )
        return phase

    def _child_phase_for_event(self, event: WorkflowEvent) -> TuiPhaseSnapshot | None:
        parent = self._phase_by_task_id.get(event.parent_task_id or "")
        if parent is None:
            return None
        phase = self._existing_phase_for_task(event)
        if phase is not None:
            return phase
        return self._ensure_child_phase(
            parent,
            event.title or event.task_id or "Task",
            task_id=event.task_id,
            detail=event.detail,
        )

    def _top_level_phase_for_event(
        self, event: WorkflowEvent
    ) -> TuiPhaseSnapshot | None:
        phase = self._existing_phase_for_task(event)
        if phase is not None:
            return phase
        phase = self._next_unassigned_top_level_phase()
        if phase is None:
            # No pre-planned slot is left — give a dynamic phase to any event
            # that carries a task_id.
            if event.task_id:
                return self._upsert_top_level_phase(
                    event.title or event.task_id,
                    task_id=event.task_id,
                    detail=event.detail,
                )
            return None
        if event.title and event.title != phase.label:
            return None
        self._sync_phase_metadata(
            phase, event.title or phase.label, event.task_id, event.detail
        )
        return phase

    def _upsert_top_level_phase(
        self,
        label: str,
        *,
        task_id: str | None = None,
        detail: str = "",
    ) -> TuiPhaseSnapshot:
        phase = self._phase_by_task_id.get(task_id or "")
        if phase is not None and phase.parent_task_id is None:
            self._sync_phase_metadata(phase, label, task_id, detail)
            return phase
        if task_id is None:
            for candidate in self._phases:
                if (
                    candidate.parent_task_id is None
                    and candidate.task_id is None
                    and candidate.label == label
                ):
                    self._sync_phase_metadata(candidate, label, task_id, detail)
                    return candidate
        phase = self._next_unassigned_top_level_phase()
        if phase is None:
            phase = TuiPhaseSnapshot(label=label, task_id=task_id, detail=detail)
            self._phases.append(phase)
        else:
            self._sync_phase_metadata(phase, label, task_id, detail)
        if task_id:
            self._phase_by_task_id[task_id] = phase
        return phase

    def _next_unassigned_top_level_phase(self) -> TuiPhaseSnapshot | None:
        for phase in self._phases:
            if phase.parent_task_id is None and phase.task_id is None:
                return phase
        return None

    def _ensure_child_phase(
        self,
        parent: TuiPhaseSnapshot,
        label: str,
        *,
        task_id: str | None = None,
        detail: str = "",
    ) -> TuiPhaseSnapshot:
        phase = self._phase_by_task_id.get(task_id or "")
        if phase is not None and phase.parent_task_id == parent.task_id:
            self._sync_phase_metadata(phase, label, task_id, detail)
            return phase
        if task_id is None:
            for child in parent.children:
                if child.label == label and child.parent_task_id == parent.task_id:
                    self._sync_phase_metadata(child, label, task_id, detail)
                    return child
        phase = TuiPhaseSnapshot(
            label=label,
            task_id=task_id,
            parent_task_id=parent.task_id,
            detail=detail,
        )
        parent.children.append(phase)
        if task_id:
            self._phase_by_task_id[task_id] = phase
        return phase

    def _sync_phase_metadata(
        self,
        phase: TuiPhaseSnapshot,
        label: str,
        task_id: str | None,
        detail: str,
    ) -> None:
        if label and (not phase.label or phase.label == phase.task_id):
            phase.label = label
        if task_id and not phase.task_id:
            phase.task_id = task_id
            self._phase_by_task_id[task_id] = phase
        if detail:
            phase.detail = detail
