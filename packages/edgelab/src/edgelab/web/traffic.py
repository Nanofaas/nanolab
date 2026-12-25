"""Planned traffic per interval, and request outcomes as they arrive."""

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# The report takes megabytes; the counts are near its start, at its first level.
COUNT = re.compile(r'^  "(planned|emitted|completed|errors|censored)": (\d+)', re.M)
COUNT_BYTES = 1024 * 1024


def planned(epoch: dict[str, Any], flow_quantum: float) -> dict[str, Any]:
    """Return what one interval's plans send where, in requests per second."""
    rates: Counter[tuple[str, str, str]] = Counter()
    nodes = {}
    for node, prepared in epoch.get("nodes", {}).items():
        result = prepared.get("result") or {}
        nodes[node] = {
            "status": result.get("status"),
            "usable": prepared.get("executionUsable"),
            "reason": result.get("reason"),
        }
        for function, plan in (
            (result.get("plan") or {}).get("functions") or {}
        ).items():
            rates[node, node, function] += plan.get("localRate") or 0
            rates[node, "cloud", function] += plan.get("cloudRate") or 0
            for assigned in plan.get("outbound") or []:
                target = node, assigned["sellerId"], function
                rates[target] += assigned["quantity"] * flow_quantum
    return {
        "epoch": epoch.get("epoch"),
        "links": [
            {"source": source, "target": target, "function": function, "rate": rate}
            for (source, target, function), rate in sorted(rates.items())
            if rate > 0
        ],
        "nodes": nodes,
    }


def final_counts(run: Path) -> dict[str, int] | None:
    """Return the counts settled by the evidence, once the report exists."""
    try:
        with (run / "report.json").open() as stream:
            found = COUNT.findall(stream.read(COUNT_BYTES))
    except (OSError, ValueError):
        return None
    return {name: int(value) for name, value in found} or None


def _address(url: str) -> str:
    return urlsplit(url).netloc


class Requests:
    """Count the load generator's rows; provisional until the evidence exists."""

    def __init__(self) -> None:
        """Start with nothing sent."""
        self._counts: Counter[str] = Counter()
        self._warmup: Counter[str] = Counter()
        self._targets: Counter[str] = Counter()
        self._names: dict[str, str] = {}
        self.skipped = 0

    def add(self, rows: list[dict[str, Any]]) -> None:
        """Count new rows, each an event wrapped in a log line of k6."""
        for envelope in rows:
            try:
                row = json.loads(envelope["msg"])
                event = row["event"]
            except (KeyError, TypeError, ValueError):
                continue
            if event not in {"emitted", "result"}:
                continue
            try:
                warmup = row["epoch"] < 0
                if event == "emitted":
                    self._names[_address(row["url"])] = row["origin"]
            except (KeyError, TypeError, ValueError):
                self.skipped += 1
                continue
            counts = self._warmup if warmup else self._counts
            counts["sent" if event == "emitted" else "answered"] += 1
            if event == "emitted" or warmup:
                continue
            succeeded = (
                row.get("statusCode") == 200 and row.get("responseStatus") == "success"
            )
            counts["succeeded" if succeeded else "failed"] += 1
            if row.get("offloadedTarget"):
                self._targets[_address(row["offloadedTarget"])] += 1

    def totals(self) -> dict[str, Any]:
        """Return the counts so far; warm-up stays apart."""
        forwarded: Counter[str] = Counter()
        for address, count in self._targets.items():
            forwarded[self._names.get(address, "unknown")] += count
        names = ("sent", "answered", "succeeded", "failed")
        return {
            **{name: self._counts[name] for name in names},
            "waiting": self._counts["sent"] - self._counts["answered"],
            "forwarded": dict(sorted(forwarded.items())),
            "warmup": {name: self._warmup[name] for name in names[:2]},
        }
