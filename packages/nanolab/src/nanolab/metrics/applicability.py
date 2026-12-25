"""Runtime publisher applicability, independent of query and task models."""

from collections.abc import Mapping

_NO_JVM = "Rust has no JVM heap, collector or thread states"
_NO_JFR = "Java Flight Recorder exists only in the JVM"
_NO_NETTY_LOOP = "Tokio exposes no per-loop backlog without tokio_unstable"

# One reason per name, as published by the Rust control plane itself in
# docs/testing/observability-progress.md. A query leaves this map as soon as
# Rust publishes its family: the Netty connection gauges and the GC source
# gauge did in 46c43072 and are asked of both servers.
_JAVA_RUNTIME_QUERIES: Mapping[str, str] = {
    "jvm_heap_used_bytes": _NO_JVM,
    "jvm_gc_collection_count": _NO_JVM,
    "jvm_gc_collection_time": _NO_JVM,
    "jvm_gc_pause_count": _NO_JVM,
    "jvm_gc_pause_sum": _NO_JVM,
    "jvm_gc_time_fraction": _NO_JVM,
    "jvm_gc_young_count": _NO_JVM,
    "jvm_gc_full_count": _NO_JVM,
    "jvm_gc_young_time": _NO_JVM,
    "jvm_gc_full_time": _NO_JVM,
    "jvm_threads_live": _NO_JVM,
    "jvm_threads_runnable": _NO_JVM,
    "jfr_vm_operation_count": _NO_JFR,
    "jfr_vm_operation_time": _NO_JFR,
    "jfr_gc_operation_time": _NO_JFR,
    "netty_eventloop_pending": _NO_NETTY_LOOP,
    "netty_eventloop_pending_per_loop": _NO_NETTY_LOOP,
}


def runtime_inapplicability(name: str, control_plane_sdk: str | None) -> str | None:
    """Exclude only reviewed Java publishers for an identified Rust control plane.

    Generic process, replica and HTTP requirements are deliberately unchanged.
    Unknown/legacy identity and Java native builds retain the existing catalogue.
    """
    if control_plane_sdk != "rust":
        return None
    return _JAVA_RUNTIME_QUERIES.get(name)
