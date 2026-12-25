"""Queries over the operator's services, shared by the export and the web page."""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

MEMORY = ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree")
LABEL = "container_label_io_nanofaas_"


# cAdvisor series per container field; True marks a counter read as its rate.
CONTAINER_SERIES = {
    "cpuUsedCores": ("container_cpu_usage_seconds_total", True),
    "memoryCurrentBytes": ("container_memory_usage_bytes", False),
    "throttledSeconds": ("container_cpu_cfs_throttled_seconds_total", True),
    "periods": ("container_cpu_cfs_periods_total", True),
    "throttledPeriods": ("container_cpu_cfs_throttled_periods_total", True),
    "quota": ("container_spec_cpu_quota", False),
    "period": ("container_spec_cpu_period", False),
    "start": ("container_start_time_seconds", False),
}


def rate(metric: str, step_seconds: int) -> str:
    """Return the rate between the last two scrapes of a counter.

    Prometheus 3 range selectors are left-open, so a window of one scrape
    period holds a single sample; irate over two periods is the last
    scrape-to-scrape delta, the same interval the sampler differenced.
    """
    return f"irate({metric}[{2 * step_seconds}s])"


def cpu_query(where: str, step_seconds: int) -> str:
    """Select per-cpu, per-mode rates, as `cpu_usage` reads them."""
    return rate(f"node_cpu_seconds_total{{{where}}}", step_seconds)


def memory_query(where: str) -> str:
    """Select the `MEMORY` gauges of node_exporter."""
    return f'{{__name__=~"node_memory_({"|".join(MEMORY)})_bytes",{where}}}'


def container_query(field: str, where: str, step_seconds: int) -> str:
    """Select one `CONTAINER_SERIES` field of every named container."""
    metric, counter = CONTAINER_SERIES[field]
    selected = f'{metric}{{{where},name!=""}}'
    return rate(selected, step_seconds) if counter else selected


def log_query(node: str, run: str) -> str:
    """Select one node's lines of one run from Loki."""
    return (
        '{job="nanofaas",node='
        + json.dumps(node)
        + "} | json | runId="
        + json.dumps(run)
    )


def cpu_usage(samples: list[tuple[float, dict[str, str]]]) -> dict[str, Any]:
    """Compute the sampler's CPU fractions from per-cpu, per-mode rates."""
    modes: dict[str, float] = defaultdict(float)
    for value, labels in samples:
        modes[labels["mode"]] += value
    total = sum(modes.values())
    if total <= 0:
        return {"cpuUtilization": None}
    # Guest time is its own metric in node_exporter, so it is not double-counted.
    busy = total - modes["idle"] - modes["iowait"] - modes["steal"]
    count = len({labels["cpu"] for _value, labels in samples})
    return {
        "vcpuCount": count,
        "cpuUtilization": busy / total,
        "cpuUsedCores": count * busy / total,
        "cpuIowaitFraction": modes["iowait"] / total,
        "cpuStealFraction": modes["steal"] / total,
    }
