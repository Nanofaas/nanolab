"""The catalogue must not fall behind the platform it observes.

A load test that does not ask for a metric records a zero, and a zero is
indistinguishable from "it did not happen". That cost a real reading: a nine-cell
comparison reported the platform refusing nothing while `sync_queue_rejected_total`
stood at 29,555, because the harness only knew `async-queue`'s counters.

So this test reads the platform's own sources — every `Counter/Gauge/Timer.builder`
name, per module — and fails when one appears that the catalogue neither collects
nor explicitly declines.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from nanolab.metrics.catalogue import (
    MODULE_QUERIES,
    MODULES_WITHOUT_QUERIES,
    completion_latency_queries,
    core_queries,
    queries_for,
    runtime_queries,
)
from nanolab.tasks.soak.prerequisite_runtime import _DEFAULT_METRICS
from nanolab.tasks.soak.runtime import POPULATION_UNITS

_METRIC_BUILDER = re.compile(
    r'(?:Counter|Gauge|Timer|DistributionSummary)\.builder\(\s*"([a-z_0-9]+)"'
)
_COUNTER_HELPER = re.compile(r'counter\(\s*\w+,\s*"([a-z_0-9]+)"')
# Enough of the call to know how Prometheus will name the result: the builder
# type decides the suffix and `baseUnit` inserts a unit before it.
_TYPED_BUILDER = re.compile(
    r"(Counter|FunctionCounter|Gauge|Timer|DistributionSummary)\.builder\("
    r'\s*"([a-z_0-9]+)"(?P<tail>.{0,400}?)\.register\(',
    re.DOTALL,
)
_BASE_UNIT = re.compile(r'\.baseUnit\(\s*"([a-z]+)"\s*\)')


def exported_name(kind: str, name: str, base_unit: str | None) -> tuple[str, ...]:
    """Compute the names Prometheus will serve for a registered meter.

    Micrometer renames on export, so the served name is not the registered one
    and the difference is invisible in the source: a counter gains `_total`, a
    declared base unit is inserted before it, and a timer becomes a
    `_seconds_count`/`_seconds_sum` pair. Querying the registered name returns
    nothing at all — silently, because an empty series is indistinguishable from
    an idle one.
    """

    def suffixed(stem: str, suffix: str) -> str:
        # Verified against a live /actuator/prometheus: a name that already ends
        # in the suffix keeps it once. `function_dispatch_total` is served as
        # itself, not `function_dispatch_total_total`, and the Timer
        # `sync_queue_wait_seconds` becomes `sync_queue_wait_seconds_count`.
        return stem if stem.endswith(suffix) else f"{stem}{suffix}"

    stem = suffixed(name, f"_{base_unit}") if base_unit else name
    if kind in ("Counter", "FunctionCounter"):
        return (suffixed(stem, "_total"),)
    if kind == "Timer":
        timer = suffixed(name, "_seconds")
        return (f"{timer}_count", f"{timer}_sum")
    if kind == "DistributionSummary":
        return (f"{stem}_count", f"{stem}_sum")
    return (name,)


def _java_sources(source_dir: Path) -> Iterator[str]:
    assert source_dir.is_dir(), f"nothing to scan in {source_dir}"
    for path in source_dir.rglob("*.java"):
        if not {"build", "test", "tests"}.intersection(
            path.relative_to(source_dir).parts
        ):
            yield path.read_text(encoding="utf-8", errors="ignore")


def _exported_metrics(source_dir: Path) -> dict[str, tuple[str, ...]]:
    """Map each registered name to the names Prometheus will actually serve."""
    exported: dict[str, tuple[str, ...]] = {}
    for text in _java_sources(source_dir):
        for match in _TYPED_BUILDER.finditer(text):
            kind, name, tail = match.group(1), match.group(2), match.group("tail")
            unit = _BASE_UNIT.search(tail)
            exported[name] = exported_name(kind, name, unit.group(1) if unit else None)
    return exported


# Names the catalogue deliberately does not collect in a run snapshot, with the
# reason. Anything not listed here and not queried is a gap, not a decision.
_NOT_COLLECTED: dict[str, str] = {
    # Sampled continuously by the concurrency watcher: a post-run snapshot would
    # record the limit the governor settled on and lose the trajectory.
    "function_target_inflight_per_pod": "sampled by the concurrency watcher",
    "function_concurrency_controller_mode": "sampled by the concurrency watcher",
    # The admin API's own behaviour, not the platform's under load.
    "controlplane_runtime_config_revision": "admin API, not a load reading",
    "controlplane_runtime_config_updates_total": "admin API, not a load reading",
    "controlplane_runtime_config_apply_duration_seconds": (
        "admin API, not a load reading"
    ),
    # Published by the HPA-facing adapter, read through kube-state-metrics instead.
    "gateway_service_target_load": "read via kube-state-metrics",
    # An info gauge that is always 1; it labels the profile rather than measuring it.
    "nanofaas_metrics_profile_info": "an info gauge, not a measurement",
    # The soak prerequisite runtime samples these as physical retained
    # populations. The basic metrics profile leaves them out and they do not
    # belong to the general load-test snapshot catalogue.
    "execution_expiry_queue_depth": "sampled by the soak population collector",
    "execution_waiters_retained": "sampled by the soak population collector",
    "function_capacity_retired_generations": (
        "sampled by the soak population collector"
    ),
    "invocation_canonical_input_bytes": ("sampled by the soak population collector"),
    "invocation_execution_reservations": ("sampled by the soak population collector"),
    # Registered on a private SimpleMeterRegistry that Prometheus never scrapes:
    # a sink for the meters of deregistered functions, so their samples stop
    # accumulating without the timers becoming null at every call site.
    "removed_function_latency_ms": "private registry, never scraped",
    "removed_function_init_duration_ms": "private registry, never scraped",
    "removed_function_queue_wait_ms": "private registry, never scraped",
    "removed_function_e2e_latency_ms": "private registry, never scraped",
    # The switch meters. `SchedulerConfiguration` registers them and is
    # `@ConditionalOnBean(SchedulingStrategy.class)`; the only
    # `SchedulingStrategy` beans on the classpath come from the `async-queue`
    # and `sync-queue` modules. So they are gated on a module — on *either*
    # queue module, which is a condition this catalogue cannot express, and one
    # `core_queries` explicitly disclaims: "asked of every run, whatever modules
    # the control plane was built with".
    #
    # Measured, on the 0.22.0 control plane, 2026-09-22. One artifact, both
    # queue module jars deleted from `BOOT-INF/lib`: it serves **no**
    # `scheduler_*` series at all, and its admin envelope (`revision` plus
    # `namespaces`) lists no `scheduler` namespace. The same artifact with the
    # jars present serves two `scheduler_active` gauges and the switch timer.
    # Asking the snapshot catalogue for these would be the over-complete failure
    # the catalogue exists to prevent: on the compose build the container soak
    # scenario uses by default (`container-deployment-provider` alone) an empty
    # series would mean "nobody could have answered", which is indistinguishable
    # from "no switch happened".
    #
    # What reads them instead is the switch step's own driver
    # (`nanolab.tasks.soak.scheduler_switch`), which scrapes the control plane's
    # exposition for all three and holds them against the switches it made and
    # the frozen budgets.
    "scheduler_active": "queue-module gated; read by the switch step's own driver",
    "scheduler_switch_duration": (
        "queue-module gated; read by the switch step's own driver"
    ),
    # Gated the same way, and one property further: the observer registers this
    # counter and increments it in the same expression, so it does not exist on
    # an artifact that has switched zero times even with both queue modules
    # loaded. Measured on the same run: absent at revision 0, then
    # `scheduler_switch_total{outcome="committed"} 1.0` after one committed
    # switch. That is the empty-is-not-zero hazard inside a single run, and it
    # is why the switch step reads the count rather than assuming a series.
    "scheduler_switch_total": "queue-module gated, and created by the first switch",
    # Found when this scan was pointed at the sources again: it had been reading
    # a directory that no longer existed. No report uses them yet.
    "scheduler_claimed": "queue-module gated; no report reads it yet",
    "scheduler_delayed": "queue-module gated; no report reads it yet",
    "scheduler_pending": "queue-module gated; no report reads it yet",
    "scheduler_submitting": "queue-module gated; no report reads it yet",
    "deployment_wakeup_protected_functions": "no report reads it yet",
    "deployment_wakeup_tracked_generations": "no report reads it yet",
    "deployment_wakeups_in_flight": "no report reads it yet",
}


def _nanofaas_root() -> Path:
    root = os.environ.get("NANOFAAS_ROOT", "")
    if not root:  # pragma: no cover - conftest already requires it
        pytest.skip("NANOFAAS_ROOT is not set")
    return Path(root)


def _module_sources(module: str) -> Path:
    return _nanofaas_root() / "platform" / "modules" / module / "src" / "main"


def _published_metrics(source_dir: Path) -> set[str]:
    names: set[str] = set()
    for text in _java_sources(source_dir):
        names.update(_METRIC_BUILDER.findall(text))
        names.update(_COUNTER_HELPER.findall(text))
    return names


def test_metric_scans_only_include_production_sources(tmp_path: Path) -> None:
    root = tmp_path / "tests" / "control-plane"
    for folder in ("src/main", "src/test", "tests", "build"):
        directory = root / folder
        directory.mkdir(parents=True)
        name = directory.name
        (directory / "Meters.java").write_text(
            f'Counter.builder("{name}").register(registry);'
        )
    assert _published_metrics(root) == {"main"}
    assert _exported_metrics(root) == {"main": ("main_total",)}


def _queried_names(function: str, modules: tuple[str, ...]) -> set[str]:
    """Every metric name the catalogue would ask Prometheus about."""
    queries = queries_for(function, modules=modules, hpa=True)
    return {name for query in queries for name in re.findall(r"[a-z_0-9]+", query.expr)}


@pytest.mark.nanofaas
def test_every_module_is_classified() -> None:
    """A module is either queried or explicitly declared as publishing nothing.

    Silence here is how `sync-queue` went unobserved for its whole existence.
    """
    modules_dir = _nanofaas_root() / "platform" / "modules"
    present = {
        child.name
        for child in modules_dir.iterdir()
        if child.is_dir() and (child / "build.gradle").is_file()
    }
    classified = set(MODULE_QUERIES) | set(MODULES_WITHOUT_QUERIES)

    assert present <= classified, (
        "these control-plane modules are neither queried nor declared as "
        f"publishing nothing: {sorted(present - classified)}"
    )


@pytest.mark.parametrize("backend", ["container", "containerd", "k8s"])
def test_the_usage_of_functions_is_collected_whatever_runs_them(backend: str) -> None:
    queries = queries_for("work", modules=(f"{backend}-deployment-provider",))
    assert {
        "function_cpu_seconds_total",
        "function_memory_working_set_bytes",
        "function_replicas_measured",
    } <= {query.name for query in queries}


def test_p2p_node_gauges_are_queried_without_function_label():
    queries = queries_for("work", modules=("p2p-discovery",), hpa=False)
    expected = {"p2p_peers", "p2p_peers_active", "p2p_peer_rtt_ms"}
    found = {query.name: query for query in queries if query.name in expected}
    assert set(found) == expected
    assert all("function=" not in query.expr for query in found.values())


@pytest.mark.nanofaas
@pytest.mark.parametrize("module", sorted(MODULE_QUERIES))
def test_a_queried_module_has_every_metric_it_publishes_collected(module: str) -> None:
    published = _published_metrics(_module_sources(module))
    queried = _queried_names("word-stats-java", (module,))
    missing = {
        name
        for name in published
        if name not in _NOT_COLLECTED and not any(name in q for q in queried)
    }

    assert not missing, (
        f"{module} publishes metrics the catalogue never asks for: {sorted(missing)}"
    )


@pytest.mark.nanofaas
def test_the_core_metrics_are_collected() -> None:
    published = _published_metrics(_nanofaas_root() / "platform" / "control-plane")
    catalogue = (
        core_queries("word-stats-java")
        + runtime_queries("word-stats-java")
        + completion_latency_queries("word-stats-java")
        # The core publishes the usage of functions; a provider has to read it.
        + MODULE_QUERIES["container-deployment-provider"]("word-stats-java")
    )
    queried = {n for q in catalogue for n in re.findall(r"[a-z_0-9]+", q.expr)}
    # Core timers are exported by Micrometer with _seconds_count/_sum suffixes,
    # so match on the stem rather than the literal registered name.
    missing = {
        name
        for name in published
        if name not in _NOT_COLLECTED
        and not any(name in q or q.startswith(name) for q in queried)
    }

    assert not missing, (
        f"the core publishes metrics nothing collects: {sorted(missing)}"
    )


@pytest.mark.nanofaas
def test_every_population_the_soak_samples_is_still_published() -> None:
    """A dropped name costs a whole soak: its series never comes, hours in."""
    sources = "".join(
        path.read_text(encoding="utf-8", errors="ignore")
        for path in (_nanofaas_root() / "platform").rglob("src/main/**/*.java")
    )
    sampled = set(POPULATION_UNITS).union(*_DEFAULT_METRICS["control-plane"].values())
    missing = {name for name in sampled if f'"{name}"' not in sources}

    assert not missing, f"the soak samples what nothing publishes: {sorted(missing)}"


def test_async_queue_snapshot_collects_dispatch_capacity() -> None:
    queries = {
        query.name: query.expr
        for query in queries_for("word-stats-java", modules=("async-queue",))
    }

    assert (
        queries["function_inFlight"] == 'function_inFlight{function="word-stats-java"}'
    )
    assert queries["function_effective_concurrency"] == (
        'function_effective_concurrency{function="word-stats-java"}'
    )
    assert "function_queue_depth_sync" not in queries
    assert "function_queue_offer_duration_count" not in queries
    assert "scheduler_visit_duration_count" not in queries


def test_async_queue_snapshot_collects_current_dispatch_diagnostics() -> None:
    queries = {
        query.name: query.expr
        for query in queries_for("word-stats-java", modules=("async-queue",))
    }
    assert queries["function_dispatchable_backlog"] == (
        'function_dispatchable_backlog{function="word-stats-java"}'
    )
    assert {name for name in queries if name.startswith("function_scheduler_")} == set()


@pytest.mark.nanofaas
def test_queries_use_the_name_prometheus_serves_not_the_one_the_code_registers() -> (
    None
):
    """Micrometer renames on export, and the rename is invisible in the source.

    The first version of this catalogue asked for `jvm_gc_collection_count`, which
    Prometheus serves as `jvm_gc_collection_count_total`. Three GC metrics were
    requested and one arrived, and nothing said so: a query for a name that does
    not exist returns an empty series, exactly like a metric that never moved.
    """
    root = _nanofaas_root()
    exported = _exported_metrics(root / "platform" / "control-plane")
    for module in MODULE_QUERIES:
        exported |= _exported_metrics(_module_sources(module))

    catalogue = queries_for("word-stats-java", modules=tuple(MODULE_QUERIES), hpa=True)
    expressions = " ".join(query.expr for query in catalogue)

    wrong = {
        registered: names
        for registered, names in exported.items()
        if registered not in _NOT_COLLECTED
        and any(name in expressions for name in names) is False
        and registered in expressions
    }

    assert not wrong, (
        "these queries use the registered name where Prometheus serves a "
        f"suffixed one: {sorted(wrong)}"
    )


def _required(queries, name: str) -> bool:
    query = next(query for query in queries if query.name == name)
    return query.required


def test_a_run_without_heap_pools_still_has_to_answer_for_its_cpu() -> None:
    """Require process_cpu_usage even when a run publishes no heap pools.

    The two used to share one flag, so a release that could not publish heap
    pools also stopped requiring process_cpu_usage - and a broken actuator scrape
    would have read as a normal G1 run. Measured on the v0.20.0 release: the G1
    native control plane publishes process_cpu_usage and no heap series.
    """
    queries = queries_for("word-stats-java", modules=(), heap_metrics_required=False)

    assert _required(queries, "process_cpu_usage") is True
    assert _required(queries, "jvm_heap_used_bytes") is False


def test_a_build_that_keeps_heap_pools_is_held_to_them() -> None:
    queries = queries_for("word-stats-java", modules=(), heap_metrics_required=True)

    assert _required(queries, "process_cpu_usage") is True
    assert _required(queries, "jvm_heap_used_bytes") is True


def _by_name(queries) -> dict[str, bool]:
    return {query.name: query.required for query in queries}


def test_container_queries_are_promoted_like_everything_else_in_the_catalogue() -> None:
    """Promote container queries through the catalogue like any other metric.

    They used to arrive as extra_prometheus_queries, appended after queries_for
    had already run its promotion - so an empty series read as a quiet zero,
    which is the failure this catalogue was written to stop.
    """
    required = _by_name(
        queries_for(
            "word-stats-java", modules=(), container_functions=("word-stats-java",)
        )
    )

    assert required["container_memory_bytes@control-plane"] is True
    assert required["container_cpu_cores@control-plane"] is True
    assert required["container_cpu_cores_max@control-plane"] is True
    assert required["container_memory_bytes@word-stats-java"] is True
    assert required["container_cpu_cores@word-stats-java"] is True


def test_the_cfs_counters_stay_optional_because_a_run_may_set_no_cpu_limit() -> None:
    """Leave the CFS counters optional, since a run may set no CPU limit.

    Promotion without this would fail every run that caps nothing: the cgroup
    keeps no quota accounting, so the series never exists.
    """
    required = _by_name(
        queries_for(
            "word-stats-java", modules=(), container_functions=("word-stats-java",)
        )
    )

    assert required["container_cpu_throttled_periods@control-plane"] is False
    assert required["container_cpu_periods@control-plane"] is False
    assert required["container_cpu_throttled_seconds@control-plane"] is False


def test_a_run_without_container_metrics_asks_for_none_of_them() -> None:
    asked = _by_name(queries_for("word-stats-java", modules=()))

    assert not [name for name in asked if name.startswith("container_")]
