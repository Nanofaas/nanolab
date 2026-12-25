"""Load-test tasks: fetch results, snapshot Prometheus, and write the reports."""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from nanolab.metrics.applicability import runtime_inapplicability
from nanolab.metrics.interpretation import point_stats as _point_stats
from nanolab.tasks.loadtest.models import PrometheusQuery, TimeWindow
from nanolab.tasks.loadtest.ports import PrometheusClient, RemoteFileFetcher
from nanolab.tasks.loadtest.prometheus import is_counter

if TYPE_CHECKING:
    from nanolab.tasks.loadtest.autoscaling import AutoscalingResult

_PROMETHEUS_SNAPSHOT = "prometheus-snapshot.json"


@dataclass
class FetchVmResults:
    """Copy a file the load VM produced onto the host machine."""

    task_id: str
    title: str
    fetcher: RemoteFileFetcher
    remote_source: str
    local_dest: Path

    def run(self) -> Path:
        """Fetch `remote_source` into `local_dest` and return the resolved path."""
        # Absolute on purpose: the fetchers shell out to scp/multipass with their
        # own working directory, so a relative destination lands wherever that
        # happens to point — for the VM providers, inside the nanoFaaS checkout.
        # The transfer then "succeeds", the run dir stays empty, and the report
        # step is the first thing to notice. mkdir here resolves against this
        # process, the transfer against another: they have to be the same path.
        destination = self.local_dest.resolve()
        destination.mkdir(parents=True, exist_ok=True)
        self.fetcher.fetch_from(self.remote_source, destination)
        return destination


def _unreachable_hint(error: Exception) -> str:
    """Say what a timeout usually means, because the word does not.

    A firewall that drops packets produces a timeout, not a refusal, so the
    message reads as "Prometheus is slow" when it means "you cannot reach
    Prometheus at all". Measured on the VM itself, a range query over a whole run
    answers in 0.7ms — this endpoint is never slow, so a timeout is a
    reachability problem every time.

    The usual cause on a cloud provider is the operator's own address having
    changed: the security rules were written for the address held when the VM was
    created, and a domestic connection does not keep one for a day.
    """
    if "timed out" not in str(error).lower():
        return ""
    return (
        ". A timeout here means the endpoint was unreachable rather than slow; "
        "on a cloud provider the usual cause is that the operator address allowed "
        "by the security rules has changed since the VM was created"
    )


@dataclass
class CapturePrometheusSnapshot:
    """Query every requested series over the run window and save the answers."""

    task_id: str
    title: str
    client: PrometheusClient
    queries: tuple[PrometheusQuery, ...]
    window: TimeWindow | Callable[[], TimeWindow]
    output_dir: Path
    # How far before k6 started to reach back. The trailing margin has a clear
    # job — catch the last scrape after the load stops — but the leading one
    # only picks up samples from before the load began, and on a run that
    # redeploys the control plane those belong to the PREVIOUS build. Measured:
    # a nine-cell comparison reported identical `jvm_gc_pause_seconds` for a JVM
    # build and a native one, which publishes that metric not at all; the series
    # came from the pod the previous cell had just replaced. Set it to 0 where
    # every run starts from a fresh process.
    lead_seconds: float | None = None
    # Supplied from the acquired recipe distribution, never inferred from samples.
    control_plane_sdk: str | None = None

    def _resolve_window(self) -> TimeWindow:
        if callable(self.window):
            return self.window()
        return self.window

    # Skew below this (seconds) is treated as no drift; margin widens the shifted
    # window to absorb the Prometheus scrape interval.
    _CLOCK_SKEW_THRESHOLD_S = 5.0
    _WINDOW_MARGIN_S = 30.0

    def _align_window(self, window: TimeWindow) -> TimeWindow:
        """Shift the host-clock window into Prometheus's clock domain.

        The window start/end come from the k6 run on the host clock, but Prometheus
        timestamps samples with the metrics-source VM clock. When those clocks drift
        (e.g. the host slept mid-run), a host-clock window misses the VM-clock
        samples. Anchor the window to Prometheus's own clock so the snapshot is
        robust to that skew. Clients without ``server_time`` (e.g. test fakes) are
        left unshifted.
        """
        lead = timedelta(
            seconds=self._WINDOW_MARGIN_S
            if self.lead_seconds is None
            else self.lead_seconds
        )
        trail = timedelta(seconds=self._WINDOW_MARGIN_S)
        expanded = TimeWindow(start=window.start - lead, end=window.end + trail)
        server_time = getattr(self.client, "server_time", None)
        if server_time is None:
            return expanded
        try:
            offset = float(server_time()) - datetime.now(UTC).timestamp()
        except (RuntimeError, OSError, ValueError, TypeError):
            return expanded
        if abs(offset) < self._CLOCK_SKEW_THRESHOLD_S:
            return expanded
        shift = timedelta(seconds=offset)
        return TimeWindow(start=expanded.start + shift, end=expanded.end + shift)

    def run(self) -> Path:
        """Write the snapshot and return its path.

        Every query is attempted and recorded before anything is raised, so a
        failure still leaves the other series on disk to explain it. Raises
        RuntimeError listing all required queries that gave no usable data.
        """
        source_window = self._resolve_window()
        wait_seconds = (
            source_window.end
            + timedelta(seconds=self._WINDOW_MARGIN_S)
            - datetime.now(UTC)
        ).total_seconds()
        if wait_seconds > 0:
            time.sleep(min(wait_seconds, self._WINDOW_MARGIN_S))
        window = self._align_window(source_window)
        metrics_dir = self.output_dir / "metrics"
        metrics_dir.mkdir(parents=True, exist_ok=True)

        # Every query is asked and every answer is written before anything is
        # raised. Failing on the first empty required series discarded the forty
        # others already collected, and those are what explain the empty one: the
        # b3 run of 2026-08-30 died on internal_scaling_recommended_replicas and
        # left an empty metrics directory behind.
        result: dict[str, dict] = {}
        not_applicable: dict[str, dict] = {}
        failures: list[str] = []
        for q in self.queries:
            reason = runtime_inapplicability(q.name, self.control_plane_sdk)
            if reason is not None:
                not_applicable[q.name] = {
                    "query": q.expr,
                    "required_by_catalogue": q.required,
                    "reason": reason,
                }
                continue
            entry: dict[str, object] = {
                "query": q.expr,
                "required": q.required,
                "points": [],
            }
            try:
                points = self.client.query_range(q.expr, window)
            except RuntimeError as exc:
                entry["error"] = str(exc)
                result[q.name] = entry
                if q.required:
                    failures.append(f"'{q.name}' failed: {exc}{_unreachable_hint(exc)}")
                continue
            entry["points"] = points
            result[q.name] = entry
            if q.required and not points:
                failures.append(f"'{q.name}' returned no data")

        snapshot = {
            "start": window.start.isoformat(),
            "end": window.end.isoformat(),
            "queries": result,
        }
        dest = metrics_dir / _PROMETHEUS_SNAPSHOT
        if self.control_plane_sdk is not None:
            snapshot["control_plane_sdk"] = self.control_plane_sdk
            snapshot["not_applicable_queries"] = not_applicable
        dest.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
        if failures:
            # All of them, not the first: one missing series is a blind spot, five
            # of them from the same publisher is a module that never started.
            raise RuntimeError(
                f"required queries with no usable data ({len(failures)}): "
                + "; ".join(failures)
                + f" - snapshot kept at {dest}"
            )
        return dest


def _render_k6_html(k6_summary: dict, prom_snapshot: dict | None) -> str:
    metrics = k6_summary.get("metrics", {})
    rows: list[str] = []
    for name, entry in metrics.items():
        if not isinstance(entry, dict):
            continue
        values = entry.get("values")
        if not isinstance(values, dict):
            values = entry
        formatted = " | ".join(
            f"{k}: {v:.3g}" if isinstance(v, float) else f"{k}: {v}"
            for k, v in values.items()
        )
        rows.append(
            f"<tr><td>{name}</td>"
            f"<td>{entry.get('type', '')}</td>"
            f"<td>{formatted}</td></tr>"
        )

    prom_section = ""
    if prom_snapshot:
        queries = prom_snapshot.get("queries", {})
        prom_rows = [
            f"<tr><td>{metric}</td><td>{len(data.get('points', []))} points</td></tr>"
            for metric, data in queries.items()
            if isinstance(data, dict)
        ]
        if prom_rows:
            prom_section = (
                "<h2>Prometheus Metrics</h2>"
                "<table><tr><th>Metric</th><th>Data</th></tr>"
                + "".join(prom_rows)
                + "</table>"
            )

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        "<title>k6 Loadtest Report</title>\n"
        "<style>\n"
        "  body { font-family: sans-serif; max-width: 1000px; "
        "margin: 0 auto; padding: 24px; }\n"
        "  h1, h2 { border-bottom: 1px solid #eee; padding-bottom: 8px; }\n"
        "  table { border-collapse: collapse; width: 100%; margin: 16px 0; }\n"
        "  th, td { border: 1px solid #ddd; padding: 8px 12px; text-align: left; }\n"
        "  th { background: #f5f5f5; font-weight: 600; }\n"
        "  tr:hover { background: #fafafa; }\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        "<h1>k6 Loadtest Report</h1>\n"
        "<h2>k6 Metrics</h2>\n"
        "<table>\n"
        "<tr><th>Metric</th><th>Type</th><th>Values</th></tr>\n"
        + "".join(rows)
        + "\n</table>\n"
        + prom_section
        + "\n</body>\n</html>"
    )


@dataclass
class WriteK6Report:
    """Render the k6 summary and any Prometheus snapshot into an HTML report."""

    task_id: str
    title: str
    data_dir: Path
    output_dir: Path

    def run(self) -> Path:
        """Write `report.html` under `output_dir` and return its path."""
        k6_summary_path = self.data_dir / "k6-summary.json"
        k6_summary = json.loads(k6_summary_path.read_text(encoding="utf-8"))

        prom_path = self.data_dir / "metrics" / _PROMETHEUS_SNAPSHOT
        prom_snapshot: dict | None = None
        if prom_path.exists():
            with contextlib.suppress(json.JSONDecodeError):
                prom_snapshot = json.loads(prom_path.read_text(encoding="utf-8"))

        self.output_dir.mkdir(parents=True, exist_ok=True)
        html = _render_k6_html(k6_summary, prom_snapshot)
        dest = self.output_dir / "report.html"
        dest.write_text(html, encoding="utf-8")
        return dest


@dataclass
class WriteLoadtestSummary:
    """Write the compact `summary.json` the comparison report reads."""

    task_id: str
    title: str
    data_dir: Path
    output_dir: Path
    autoscaling: AutoscalingResult | None = None

    def run(self) -> Path:
        """Collect the selected k6 metrics and point stats, then write summary.json."""
        k6 = json.loads((self.data_dir / "k6-summary.json").read_text(encoding="utf-8"))
        prometheus_path = self.data_dir / "metrics" / _PROMETHEUS_SNAPSHOT
        prometheus = (
            json.loads(prometheus_path.read_text(encoding="utf-8"))
            if prometheus_path.exists()
            else {"queries": {}}
        )
        selected = ("http_reqs", "http_req_failed", "http_req_duration", "checks")
        summary = {
            "schema_version": 1,
            "k6": {name: k6.get("metrics", {}).get(name, {}) for name in selected},
            "prometheus": {
                name: _point_stats(
                    entry.get("points", []),
                    counter=is_counter(name, entry.get("metric_type")),
                )
                for name, entry in prometheus.get("queries", {}).items()
            },
            "autoscaling": asdict(self.autoscaling.result)
            if self.autoscaling
            else None,
        }
        self.output_dir.mkdir(parents=True, exist_ok=True)
        destination = self.output_dir / "summary.json"
        destination.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return destination
