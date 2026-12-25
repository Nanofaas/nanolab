"""CPU and memory of nodes and containers, from Prometheus or from the run."""

import json
import math
import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from functools import lru_cache
from itertools import pairwise
from pathlib import Path
from statistics import median
from threading import Lock
from typing import Any

from edgelab.one_shot.queries import (
    LABEL,
    container_query,
    cpu_query,
    cpu_usage,
    memory_query,
)
from edgelab.web.services import Service, UnavailableError

STEP = 5
WINDOW = 600
FILE_ROWS = 500  # with at most one gap after each: 1,000 points
TIME = re.compile(rb'"timestampUtc":\s*"([^"]+)"')
# The page's name for each container value, and the exported field.
CONTAINER = {
    "cpu": "cpuUsedCores",
    "memory": "memoryCurrentBytes",
    "throttled": "throttledSeconds",
}

_live: dict[Path, tuple[datetime, dict[str, Any]]] = {}
_lock = Lock()


def node_series(
    run: Path, endpoints: dict[str, Any], *, live: bool, now: datetime
) -> dict[str, Any]:
    """Return the nodes' recent series, or say why there are none.

    Only a live run is asked of Prometheus, at most once in five seconds: on
    the same port there may be another experiment's.
    """
    if not live:
        return _from_files(run)
    with _lock:
        asked, shown = _live.get(run, (None, {}))
        if asked is None or (now - asked).total_seconds() >= STEP:
            try:
                nodes = _from_prometheus(endpoints.get("prometheus"), now)
                shown = {"source": "prometheus", "reason": None, "nodes": nodes}
            except UnavailableError as error:
                shown = _unavailable(str(error))
            _live.clear()  # one person follows one run
            _live[run] = now, shown
        return shown


def _unavailable(reason: str) -> dict[str, Any]:
    return {"source": "unavailable", "reason": reason, "nodes": {}}


def _container_name(name: str, function: str | None, replica: object) -> str:
    return f"{function} r{replica}" if function else name


def _line(values: dict[int, float], grid: Iterable[int]) -> list[list[Any]]:
    """Return a point for every step from the first value on; none is a gap."""
    if not values:
        return []
    first = min(values)
    return [[at, values.get(at)] for at in grid if at >= first]


def _from_prometheus(url: str | None, now: datetime) -> dict[str, Any]:
    service = Service("Prometheus", url)
    end = int(now.timestamp()) // STEP * STEP
    grid = range(end - WINDOW, end + 1, STEP)

    def series(query: str) -> Iterable[tuple[dict[str, str], dict[int, float]]]:
        asked = {"query": query, "start": grid[0], "end": end, "step": STEP}
        for found in service.ask("/api/v1/query_range", asked):
            values = {int(at): float(value) for at, value in found["values"]}
            yield (
                found["metric"],
                {at: value for at, value in values.items() if math.isfinite(value)},
            )

    where = 'node!=""'
    modes: dict[str, dict[int, list]] = defaultdict(lambda: defaultdict(list))
    for labels, values in series(cpu_query(where, STEP)):
        for at, value in values.items():
            modes[labels["node"]][at].append((value, labels))
    sizes: dict[str, dict[str, dict[int, float]]] = defaultdict(dict)
    for labels, values in series(memory_query(where)):
        sizes[labels["node"]][labels["__name__"]] = values
    nodes: dict[str, Any] = {}
    for node in sorted(modes.keys() | sizes.keys()):
        usage = {
            at: used
            for at, samples in modes[node].items()
            if (used := cpu_usage(samples)["cpuUtilization"]) is not None
        }
        total = sizes[node].get("node_memory_MemTotal_bytes", {})
        available = sizes[node].get("node_memory_MemAvailable_bytes", {})
        used = {at: total[at] - available[at] for at in total.keys() & available.keys()}
        nodes[node] = {
            "cpu": _line(usage, grid),
            "memory": _line(used, grid),
            "containers": {},
        }
    for shown, field in CONTAINER.items():
        for labels, values in series(container_query(field, where, STEP)):
            node = nodes.get(labels["node"])
            if node is None or not values:
                continue
            name = _container_name(
                labels["name"],
                labels.get(LABEL + "function", "").split("/", 1)[-1],
                labels.get(LABEL + "replica"),
            )
            container = node["containers"].setdefault(name, dict.fromkeys(CONTAINER))
            container[shown] = _line(values, grid)
    for node in nodes.values():
        for container in node["containers"].values():
            longest = max(filter(None, container.values()), key=len)
            for shown, line in container.items():
                container[shown] = line or [[at, None] for at, _value in longest]
    return nodes


def _from_files(run: Path) -> dict[str, Any]:
    paths = sorted((run / "vm-resources").glob("*.jsonl"))
    if not paths:
        return _unavailable("this run recorded no resources")
    nodes = {}
    for path in paths:
        found = path.stat()
        nodes[path.stem] = _read_node(path, found.st_mtime_ns, found.st_size)
    return {"source": "file", "reason": None, "nodes": nodes}


def _row(line: bytes) -> dict[str, Any] | None:
    """Return one sample; a damaged or half-written one is a gap."""
    try:
        row = json.loads(line)
        return row if isinstance(row, dict) else None
    except ValueError:
        return None


@lru_cache(maxsize=16)
def _read_node(path: Path, _modified: int, _size: int) -> dict[str, Any]:
    """Thin one node's rows, keeping every gap between those shown."""
    times: list[float] = []
    offsets: list[int] = []
    rows: list[tuple[float, dict[str, Any] | None]] = []
    with path.open("rb") as stream:
        offset = 0
        for line in stream:
            found = TIME.search(line)
            if found is not None:
                at = datetime.fromisoformat(found.group(1).decode())
                times.append(at.timestamp())
                offsets.append(offset)
            offset += len(line)
        steps = [after - before for before, after in pairwise(times)]
        period = median(steps) if steps else STEP
        stride = math.ceil(len(times) / FILE_ROWS)
        for start in range(0, len(times), stride or 1):
            stream.seek(offsets[start])
            rows.append((times[start], _row(stream.readline())))
            for index in range(start, min(start + stride, len(steps))):
                if steps[index] > 1.5 * period:
                    rows.append((times[index] + period, None))
                    break
    node: dict[str, Any] = {
        "cpu": [[at, row and row.get("cpuUtilization")] for at, row in rows],
        "memory": [[at, row and row.get("memoryUsedBytes")] for at, row in rows],
        "containers": {},
    }
    for index, (_at, row) in enumerate(rows):
        for entry in (row or {}).get("containers", []):
            name = _container_name(
                entry["containerName"], entry.get("function"), entry.get("replica")
            )
            container = node["containers"].get(name)
            if container is None:
                container = node["containers"][name] = {
                    shown: [[later, None] for later, _row in rows[index:]]
                    for shown in CONTAINER
                }
            place = index - len(rows)
            throttled = entry.get("throttledUsecDelta")
            container["cpu"][place][1] = entry.get("cpuUsedCores")
            container["memory"][place][1] = entry.get("memoryCurrentBytes")
            container["throttled"][place][1] = (
                None if throttled is None else throttled / 1e6 / period
            )
    return node
