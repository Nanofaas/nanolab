"""Rebuild the run's vm-resources rows from the workbench Prometheus.

node_exporter and cAdvisor are scraped every `step_seconds` with honor_timestamps
false, so a sample's timestamp is its scrape time. One row per scrape keeps the
shape the sampler wrote; `policy.json` records the scrape period, which
`summarize_resources` uses as its slot size.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from nanolab.api import query_prometheus_range_series

from edgelab.config.inputs import workbench_collections_path
from edgelab.one_shot.queries import (
    CONTAINER_SERIES,
    LABEL,
    MEMORY,
    container_query,
    cpu_query,
    cpu_usage,
    memory_query,
)
from edgelab.one_shot.vm_resources import telemetry_policy
from edgelab.tasks.artifacts import canonical_bytes, write_immutable_artifact


@dataclass(frozen=True)
class NodeRoles:
    """One node's container name -> role map, and its observer containers."""

    roles: Mapping[str, str]
    observers: tuple[str, ...] = ()


def _points(url: str, query: str, start: datetime, end: datetime, step: int):
    """Group a range query's samples by step point."""
    grouped: dict[str, list[tuple[float, dict[str, str]]]] = defaultdict(list)
    for point in query_prometheus_range_series(
        url, query, start, end, step, preserve_labels=True
    ):
        grouped[point["timestamp"]].append((point["value"], point["labels"]))
    return grouped


def _memory(samples: list[tuple[float, dict[str, str]]]) -> dict[str, int]:
    values = {
        labels["__name__"].removeprefix("node_memory_").removesuffix("_bytes"): int(
            value
        )
        for value, labels in samples
    }
    if not set(MEMORY) <= values.keys():
        return {}
    total, available, swap, free = (values[key] for key in MEMORY)
    return {
        "memoryTotalBytes": total,
        "memoryAvailableBytes": available,
        "memoryUsedBytes": total - available,
        "swapTotalBytes": swap,
        "swapFreeBytes": free,
        "swapUsedBytes": swap - free,
    }


def _identity(labels: dict[str, str], roles: NodeRoles) -> dict[str, Any]:
    """Identify a container as the sampler did, from cAdvisor's name and labels."""
    name = labels["name"]
    role, function, replica = roles.roles.get(name, "other"), None, None
    if name not in roles.roles and labels.get(LABEL + "managed") == "true":
        role = "function"
        function = labels[LABEL + "function"].split("/", 1)[-1]
        replica = int(labels[LABEL + "replica"])
    # cAdvisor's id is the cgroup path: /system.slice/docker-<id>.scope or /docker/<id>
    container = Path(labels["id"]).name.removeprefix("docker-").removesuffix(".scope")
    return {
        "containerId": container,
        "containerName": name,
        "role": role,
        "function": function,
        "replica": replica,
    }


def _containers(
    series: Mapping[str, list[tuple[float, dict[str, str]]]],
    roles: NodeRoles,
    *,
    vcpus: int | None,
    step: int,
) -> dict[str, dict[str, Any]]:
    """Build the sampler's container entries at one step point, keyed by id."""
    raw: dict[str, dict[str, float]] = defaultdict(dict)
    identities: dict[str, dict[str, Any]] = {}
    for field, samples in series.items():
        for value, labels in samples:
            identity = _identity(labels, roles)
            key = identity["containerId"]
            identities[key] = identity
            # cAdvisor may split usage per cpu; the container's value is the sum.
            raw[key][field] = raw[key].get(field, 0.0) + value
    found = {}
    for key in sorted(identities):
        values = raw[key]
        cores = values.get("cpuUsedCores")
        quota = (
            values["quota"] / values["period"]
            if values.get("quota", 0) > 0 and values.get("period")
            else None
        )

        def delta(field: str, scale: float = 1, values=values) -> int | None:
            # The sampler's deltas cover one sample interval: rate x period.
            value = values.get(field)
            return None if value is None else round(value * step * scale)

        memory = values.get("memoryCurrentBytes")
        start = values.get("start")
        found[key] = {
            **identities[key],
            # The start time tells a restarted container from its predecessor,
            # as the sampler's PID:start-ticks did.
            "incarnation": None if start is None else repr(start),
            "cpuUsedCores": cores,
            "cpuVmFraction": cores / vcpus if cores is not None and vcpus else None,
            "cpuQuotaCores": quota,
            "cpuQuotaFraction": cores / quota if cores is not None and quota else None,
            "memoryCurrentBytes": None if memory is None else int(memory),
            "periodsDelta": delta("periods"),
            "throttledPeriodsDelta": delta("throttledPeriods"),
            "throttledUsecDelta": delta("throttledSeconds", 1e6),
        }
    return found


def _images() -> dict[str, str]:
    roles = workbench_collections_path() / "ansible_collections/nanofaas/workbench"
    return {
        component: yaml.safe_load(
            (roles / "roles" / role / "defaults/main.yml").read_text()
        )[role + "_image"]
        for component, role in (
            ("node-exporter", "node_exporter"),
            ("cadvisor", "cadvisor"),
        )
    }


def export_vm_resources(
    prometheus_url: str,
    run_dir: Path,
    *,
    nodes: Mapping[str, NodeRoles],
    start: datetime,
    end: datetime,
    step_seconds: int,
) -> None:
    """Write `vm-resources/<node>.jsonl` and `policy.json` from Prometheus."""
    directory = run_dir / "vm-resources"
    # ponytail: one range query per series covers the whole window, so a window
    # longer than Prometheus' 11000 points per series (~15 h at a 5 s step) is
    # refused; chunk the window into sub-ranges if a run ever lasts longer.
    for node, roles in nodes.items():
        where = f'node="{node}"'

        def points(query: str) -> dict[str, list[tuple[float, dict[str, str]]]]:
            return _points(prometheus_url, query, start, end, step_seconds)

        # A failed scrape marks the series stale, so its step point is absent:
        # the gap stays a missing slot instead of repeating the last scrape.
        scrapes = points(f"timestamp(node_memory_MemTotal_bytes{{{where}}})")
        memory = points(memory_query(where))
        cpu = points(cpu_query(where, step_seconds))
        containers = {
            field: points(container_query(field, where, step_seconds))
            for field in CONTAINER_SERIES
        }
        # Keep the current ID per mandatory name; a recreated container replaces it.
        expected: dict[str, str] = {}
        for by_step in containers.values():
            for step in sorted(by_step):
                for _value, labels in by_step[step]:
                    if labels["name"] in roles.roles:
                        expected.setdefault(
                            labels["name"], _identity(labels, roles)["containerId"]
                        )
        rows = []
        previous = None
        for step in sorted(scrapes):
            ((scraped, _labels),) = scrapes[step]
            if scraped == previous:
                continue  # two step points read the same scrape
            previous = scraped
            row: dict[str, Any] = {
                "schemaVersion": 1,
                "timestampUtc": datetime.fromtimestamp(scraped, UTC).isoformat(),
                "node": node,
                "errors": [],
                **_memory(memory.get(step, [])),
                **cpu_usage(cpu.get(step, [])),
            }
            found = _containers(
                {field: by_step.get(step, []) for field, by_step in containers.items()},
                roles,
                vcpus=row.get("vcpuCount"),
                step=step_seconds,
            )
            present = {entry["containerName"] for entry in found.values()}
            row["errors"] = [
                {
                    "containerName": name,
                    "role": roles.roles[name],
                    "error": "mandatory container missing from cAdvisor",
                }
                for name in sorted(roles.roles.keys() - present)
            ]
            expected.update(
                {
                    entry["containerName"]: entry["containerId"]
                    for entry in found.values()
                    if entry["containerName"] in roles.roles
                }
            )
            keys = ("containerId", "containerName", "role", "function", "replica")
            row["containerInventory"] = [
                {key: entry[key] for key in keys} for entry in found.values()
            ]
            row["expectedContainerIds"] = sorted(set(expected.values()) | found.keys())
            row["containers"] = list(found.values())
            observers = [
                entry
                for entry in found.values()
                if entry["containerName"] in roles.observers
            ]
            cores = [
                e["cpuUsedCores"] for e in observers if e["cpuUsedCores"] is not None
            ]
            sizes = [
                e["memoryCurrentBytes"]
                for e in observers
                if e["memoryCurrentBytes"] is not None
            ]
            # Ruling 2: the observer containers stand where the sampler's own
            # cost stood; the RSS peak over a run is the max of these sums.
            row["sampler"] = {"cpuUsedCores": sum(cores) if cores else None}
            if sizes:
                row["sampler"]["memoryRssPeakBytes"] = sum(sizes)
            rows.append(canonical_bytes(row) + b"\n")
        # A node Prometheus never scraped gets an empty file: every slot is missing.
        write_immutable_artifact(directory / f"{node}.jsonl", b"".join(rows))
    policy = {
        **telemetry_policy(),
        "periodSeconds": step_seconds,
        "exporterImages": _images(),
    }
    write_immutable_artifact(directory / "policy.json", canonical_bytes(policy))
