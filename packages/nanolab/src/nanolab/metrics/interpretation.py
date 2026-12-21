"""Shared measurement readers and local counter classification policy."""

from collections.abc import Mapping
from typing import Any

from sonata_tasks import k6
from sonata_tasks.k6 import k6_value as k6_value
from sonata_tasks.metrics import counter_delta as counter_delta
from sonata_tasks.metrics import finite_number as finite_number
from sonata_tasks.metrics import point_stats as point_stats


def k6_values(metrics: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    """Recover a missing HTTP failure rate only from consistent k6 samples."""
    values = k6.k6_values(metrics, name)
    if name != "http_req_failed" or "rate" in values or "value" in values:
        return values
    total = k6.k6_values(metrics, "http_reqs").get("count")
    if type(total) is not int or total <= 0:
        return values
    # http_req_failed is a Rate whose true samples ("passes") are failures.
    counts = {key: values[key] for key in ("passes", "fails") if key in values}
    if not counts or any(
        type(n) is not int or not 0 <= n <= total for n in counts.values()
    ):
        return values
    if len(counts) == 2 and sum(counts.values()) != total:
        return values
    failed = counts["passes"] if "passes" in counts else total - counts["fails"]
    return {**values, "rate": failed / total}


def is_counter(name: str, metric_type: str | None = None) -> bool:
    """Use explicit publisher type before Prometheus naming conventions."""
    if metric_type is not None:
        return metric_type == "counter"
    metric = name.split("@", 1)[0].split("{", 1)[0].strip()
    return (
        metric.endswith(("_total", "_count", "_sum")) or metric == "function_dispatch"
    )
