"""Runtime publisher applicability, independent of query and task models."""

_JAVA_RUNTIME_QUERIES = frozenset(
    {
        "jvm_heap_used_bytes",
        "jvm_gc_collection_count",
        "jvm_gc_collection_time",
        "jvm_gc_pause_count",
        "jvm_gc_pause_sum",
        "jvm_gc_time_fraction",
        "gc_metrics_source_mxbean",
        "jfr_vm_operation_count",
        "jfr_vm_operation_time",
        "jfr_gc_operation_time",
        "jvm_gc_young_count",
        "jvm_gc_full_count",
        "jvm_gc_young_time",
        "jvm_gc_full_time",
        "netty_connections_active",
        "netty_connections",
        "netty_eventloop_pending",
        "netty_eventloop_pending_per_loop",
        "jvm_threads_live",
        "jvm_threads_runnable",
    }
)


def runtime_inapplicability(name: str, control_plane_sdk: str | None) -> str | None:
    """Exclude only reviewed Java publishers for an identified Rust control plane.

    Generic process, replica and HTTP requirements are deliberately unchanged.
    Unknown/legacy identity and Java native builds retain the existing catalogue.
    """
    if control_plane_sdk == "rust" and name in _JAVA_RUNTIME_QUERIES:
        return "Rust control plane has no JVM, JFR or Reactor Netty publisher"
    return None
