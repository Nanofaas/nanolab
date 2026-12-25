"""Runtime applicability uses acquired recipe identity, never missing samples."""

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from sonata_engine import Steps, Workflow
from sonata_tasks.execution.bindings import RoleBindings, RoleBoundCommandTaskExecutor

from nanolab.metrics.catalogue import queries_for
from nanolab.plans.loadtest import _build_steps_after
from nanolab.tasks.loadtest import CapturePrometheusTask, EvaluateGateTask
from nanolab.tasks.platform import PlatformFunction, PlatformRequest
from nanolab.tasks.recipes.workflow import RecipeBinding
from nanolab.tasks.resource_tasks import call, resource_of
from tests.tasks.loadtest.test_workflow import (
    FakeRunK6,
    RecordingExecutor,
    RunK6Task,
    _inputs,
)
from tests.tasks.recipes.test_validation import distribution as make_distribution

JVM_NETTY_REQUIRED = {
    "jvm_heap_used_bytes",
    "jvm_threads_live",
    "jvm_threads_runnable",
    "netty_eventloop_pending",
    "netty_eventloop_pending_per_loop",
}
GENERIC_MISSING = {
    "process_uptime_seconds",
    "process_cpu_usage",
    "replica_snapshot_entries",
    "replica_snapshot_observation_age_seconds_max",
    "replica_snapshot_refresh_queue_depth",
    "replica_snapshot_refresh_active",
    "replica_snapshot_refresh_rejected_total",
    "replica_snapshot_refresh_failed_total",
    "replica_snapshot_refresh_count",
    "replica_snapshot_refresh_sum",
    "http_server_ok_count",
    "http_server_ok_sum",
    # Published by Rust since control-plane-rust 46c43072: no longer Java-only.
    "netty_connections_active",
    "netty_connections",
}


def capture(tmp_path, sdk, mode, missing):
    value = make_distribution(tmp_path)
    value = replace(
        value,
        components=(
            replace(value.components[0], sdk=sdk or "java", mode=mode),
            *value.components[1:],
        ),
    )
    distribution = resource_of(
        "Verified distribution", lambda _: value, lambda *_: None
    )
    request = PlatformRequest(
        backend="container",
        functions=(PlatformFunction("word-stats-java", "fixture", "{}", ()),),
        recipe=RecipeBinding(distribution, {}, tmp_path) if sdk else None,
    )
    by_expr = {q.expr: q.name for q in queries_for("word-stats-java", modules=())}
    asked = []

    class Client:
        def query_range(
            self, expr, window, step_seconds=5
        ) -> list[dict[str, float | str]]:
            name = by_expr[expr]
            asked.append(name)
            return [] if name in missing else [{"timestamp": 0.0, "value": 1.0}]

    bindings = RoleBindings({"host": RecordingExecutor()})
    steps = _build_steps_after(
        remote=False,
        executor=RoleBoundCommandTaskExecutor(bindings),
        summary_path=tmp_path / "k6-summary.json",
        run_dir=tmp_path,
        fetcher=None,
        watcher=None,
        replica_probe=None,
        bindings=bindings,
        request=request,
        target=SimpleNamespace(name="word-stats-java"),
        replica_floor=1,
        prometheus_client=Client(),
    )
    snapshot = next(step for step in steps if isinstance(step, CapturePrometheusTask))
    seen = []
    workflow = Workflow(workflow_id="runtime-metrics")
    workflow.add(
        Steps(
            title="Measure fixture",
            steps=(
                RunK6Task(run_k6=FakeRunK6()),
                snapshot,
                call("Retain outcome", lambda inputs: seen.append(inputs.upstream())),
            ),
        ),
        requires=(distribution,) if sdk else (),
    )
    workflow.run()
    return (
        seen[0],
        json.loads((tmp_path / "metrics/prometheus-snapshot.json").read_text()),
        asked,
    )


def test_verified_rust_excludes_only_inapplicable_publishers(tmp_path: Path):
    outcome, snapshot, asked = capture(tmp_path, "rust", "rust", JVM_NETTY_REQUIRED)
    assert outcome.snapshot_gaps is None
    EvaluateGateTask().run(_inputs(outcome))
    assert not JVM_NETTY_REQUIRED.intersection(asked)
    assert snapshot["not_applicable_queries"].keys() >= JVM_NETTY_REQUIRED
    assert snapshot["control_plane_sdk"] == "rust"
    name = "jfr_vm_operation_time"
    assert name not in asked
    assert snapshot["not_applicable_queries"][name]["reason"]
    assert "points" not in snapshot["not_applicable_queries"][name]
    # Rust publishes the source gauge ("unavailable"), so the question is asked.
    assert "gc_metrics_source_mxbean" in asked
    for name in GENERIC_MISSING:
        assert snapshot["queries"][name]["required"] is True
        assert snapshot["queries"][name]["points"]


@pytest.mark.parametrize(
    ("sdk", "mode"), [(None, "jvm"), ("java", "jvm"), ("java", "native")]
)
def test_legacy_and_java_native_keep_existing_requirements(tmp_path: Path, sdk, mode):
    # A stale/raw disk claim must not override acquired provenance or opt legacy in.
    (tmp_path / "build-metadata.json").write_text(
        '{"sdk":"rust","build":{"type":"rust"}}'
    )
    outcome, snapshot, asked = capture(tmp_path, sdk, mode, JVM_NETTY_REQUIRED)
    assert set(asked) >= JVM_NETTY_REQUIRED
    if sdk is None:
        assert "control_plane_sdk" not in snapshot
        assert "not_applicable_queries" not in snapshot
    assert all(snapshot["queries"][name]["required"] for name in JVM_NETTY_REQUIRED)
    with pytest.raises(RuntimeError, match="required queries"):
        EvaluateGateTask().run(_inputs(outcome))


def test_rust_still_fails_for_every_generic_gap(tmp_path: Path):
    outcome, snapshot, _ = capture(
        tmp_path, "rust", "rust", JVM_NETTY_REQUIRED | GENERIC_MISSING
    )
    assert f"({len(GENERIC_MISSING)})" in outcome.snapshot_gaps
    for name in GENERIC_MISSING:
        assert f"'{name}' returned no data" in outcome.snapshot_gaps
        assert snapshot["queries"][name]["required"] is True
        assert snapshot["queries"][name]["points"] == []
    assert not JVM_NETTY_REQUIRED.intersection(snapshot["queries"])
    with pytest.raises(RuntimeError, match="required queries"):
        EvaluateGateTask().run(_inputs(outcome))


def test_invalid_control_plane_provenance_does_not_opt_into_rust(tmp_path: Path):
    with pytest.raises(ValueError, match="supported control plane"):
        capture(tmp_path, "rust", "native", JVM_NETTY_REQUIRED)
    assert not (tmp_path / "metrics/prometheus-snapshot.json").exists()


def test_rust_applicability_does_not_relax_k6_thresholds(tmp_path: Path):
    outcome, _, _ = capture(tmp_path, "rust", "rust", JVM_NETTY_REQUIRED)
    failed = replace(outcome, k6=replace(outcome.k6, passed=False))
    with pytest.raises(RuntimeError, match="thresholds failed"):
        EvaluateGateTask().run(_inputs(failed))


def test_unreviewed_names_and_unknown_identity_keep_requirements():
    from nanolab.metrics.applicability import runtime_inapplicability

    assert runtime_inapplicability("jvm_custom_workload_counter", "rust") is None
    assert runtime_inapplicability("jvm_heap_used_bytes", "unknown") is None
    assert (
        runtime_inapplicability("jvm_heap_used_bytes@word-stats-java", "rust") is None
    )


def test_scheduler_gauges_are_required_with_the_engine_only():
    gauges = {
        f"scheduler_{state}"
        for state in ("pending", "claimed", "submitting", "delayed")
    }
    asked = {
        q.name: q for q in queries_for("word-stats-java", modules=("async-queue",))
    }
    assert asked.keys() >= gauges
    assert all(asked[name].required for name in gauges)
    without = {q.name for q in queries_for("word-stats-java", modules=("sync-queue",))}
    assert not gauges & without
