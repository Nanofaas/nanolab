"""Serve recorded and running experiments, read only, on this computer."""

import argparse
import json
import os
import re
import resource
import shutil
from collections import deque
from datetime import UTC, datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
from threading import Lock
from typing import Any, cast
from urllib.parse import parse_qs

from edgelab.one_shot.recording import latest_manifest
from edgelab.web.logs import UnknownNodeError, log_lines
from edgelab.web.resources import node_series
from edgelab.web.runs import find_runs, read_document, summarize
from edgelab.web.tail import JsonlTail
from edgelab.web.traffic import Requests, final_counts, planned

STATIC = Path(__file__).parent / "static"
TYPES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "plotly.js": "text/javascript; charset=utf-8",
}
PAGE_POLICY = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:"
)
RUN = re.compile(r"/api/runs/([0-9a-f]{12})(?:/(epochs|resources|logs|report))?")
EVENTS = 50
OPEN_RUNS = 4
MEMORY_BYTES = 1024**3


class NotListedError(Exception):
    """The address names nothing that is served."""


class OpenRun:
    """What was read so far of one run's growing files."""

    def __init__(self, path: Path) -> None:
        """Follow the files of the run, or of its latest repetition."""
        self.path = path
        self.epochs: list[dict[str, Any]] = []
        self.requests = Requests()
        self.events: deque[dict[str, Any]] = deque(maxlen=EVENTS)
        self._epochs = JsonlTail(path / "epochs.jsonl")
        self._requests = JsonlTail(path / "generator.jsonl")
        self._skipped = 0

    @property
    def skipped(self) -> int:
        """Count the damaged rows, which the plan and the counts leave out."""
        return self._skipped + self._epochs.rejected + self.requests.skipped

    def follow(self, flow_quantum: float, *, settled: bool) -> bool:
        """Read what is new, a bounded piece; tell whether more is waiting."""
        for row in self._epochs.read():
            try:
                self.epochs.append(planned(row, flow_quantum))
            except (AttributeError, KeyError, TypeError):
                self._skipped += 1
        if settled:  # the report replaces hundreds of megabytes of rows
            return self._epochs.behind
        self.requests.add(self._requests.read())
        return self._epochs.behind or self._requests.behind


class Experiments:
    """Read the runs under one folder; nothing is ever written there."""

    def __init__(self, root: Path) -> None:
        """Serve the runs found under `root`."""
        self.root = root
        self._lock = Lock()
        self._open: dict[Path, OpenRun] = {}
        self._events: dict[Path, tuple[deque, list[JsonlTail]]] = {}

    def runs(self) -> list[dict[str, Any]]:
        """Summarize every run; one that cannot be read does not hide the rest."""
        return [
            {"id": run.id, **self._summary(run.path)} for run in find_runs(self.root)
        ]

    def _summary(self, path: Path) -> dict[str, Any]:
        try:
            return summarize(path, datetime.now(UTC))
        except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
            return {
                "name": path.name,
                "lifecycle": "unknown",
                "validity": "not-evaluated",
                "problems": [f"unreadable: {error!r}"],
            }

    def path(self, identity: str) -> Path:
        """Return a listed run's folder; only the list names folders."""
        for run in find_runs(self.root):
            if run.id == identity:
                return run.path
        raise NotListedError

    def _follow(self, path: Path) -> tuple[OpenRun, dict[str, Any], Any, bool]:
        manifest_path = latest_manifest(path)
        manifest = read_document(manifest_path, []) if manifest_path else {}
        directory = manifest_path.parent if manifest_path else path
        settled = final_counts(directory)
        run = self._open.pop(directory, None) or OpenRun(directory)
        self._open[directory] = run  # the most recent is last
        while len(self._open) > OPEN_RUNS:
            del self._open[next(iter(self._open))]
        behind = run.follow(
            manifest.get("flow_quantum", 0), settled=settled is not None
        )
        return run, manifest, settled, behind

    def _recent_events(self, path: Path) -> list[dict[str, Any]]:
        if path not in self._events:
            self._events.clear()
            names = ("supervision.jsonl", "progress.jsonl")
            tails = [JsonlTail(path / name) for name in names]
            self._events[path] = deque(maxlen=EVENTS), tails
        events, tails = self._events[path]
        found = [
            {
                "at": row.get("atUtc"),
                "kind": row.get("kind") or row.get("stage"),
                "title": row.get("title") or row.get("name") or row.get("node"),
                "detail": row.get("cause") or row.get("error") or row.get("detail"),
            }
            for tail in tails
            for row in tail.read()
            if row.get("kind") not in {"heartbeat", "log.line"}
        ]
        ordered = sorted([*events, *found], key=lambda event: event["at"] or "")
        events.clear()
        events.extend(ordered)
        return list(events)

    def run(self, path: Path) -> dict[str, Any]:
        """Return everything the page of one run refreshes every two seconds."""
        with self._lock:
            run, manifest, settled, behind = self._follow(path)
            events = self._recent_events(path)
        described = {
            node.get("id"): node
            for node in (manifest.get("parameters") or {}).get("nodes") or []
        }
        # Before the first row the counts are unknown, not zero.
        recorded = settled is None and (run.path / "generator.jsonl").exists()
        provisional = run.requests.totals() if recorded else None
        return {
            "summary": self._summary(path),
            "manifest": {
                name: manifest.get(name)
                for name in (
                    "environment_fingerprint",
                    "trace_sha256",
                    "period_seconds",
                    "functions",
                    "provider",
                    "purpose",
                )
            },
            "nodes": [
                {"id": name}
                | {
                    field: described.get(name, {}).get(field)
                    for field in ("kind", "cpus", "memoryMiB")
                }
                for name in manifest.get("nodes", [])
            ],
            "plan": run.epochs[-1] if run.epochs else None,
            "requests": {"settled": settled, "provisional": provisional},
            "events": events,
            "behind": behind,
            "skipped": run.skipped,
        }

    def epochs(self, path: Path) -> list[dict[str, Any]]:
        """Return the plans of every interval read so far."""
        with self._lock:
            return list(self._follow(path)[0].epochs)

    def _live(self, path: Path) -> tuple[bool, dict[str, Any]]:
        status = read_document(path / "status.json", [])
        lifecycle = self._summary(path)["lifecycle"]
        return lifecycle in {"running", "cleanup"}, status.get("endpoints") or {}

    def resources(self, path: Path, node: str | None) -> dict[str, Any]:
        """Return the nodes' series, with containers only for `node`."""
        live, endpoints = self._live(path)
        manifest = latest_manifest(path)
        shown = node_series(
            manifest.parent if manifest else path,
            endpoints,
            live=live,
            now=datetime.now(UTC),
        )
        nodes = {
            name: series
            if name == node
            else {key: series[key] for key in ("cpu", "memory")}
            for name, series in shown["nodes"].items()
        }
        return shown | {"nodes": nodes}

    def logs(self, path: Path, node: str | None) -> dict[str, Any]:
        """Return one node's newest lines."""
        live, endpoints = self._live(path)
        try:
            return log_lines(path, endpoints, live=live, node=node or "")
        except UnknownNodeError as error:
            raise NotListedError from error

    def report(self, path: Path) -> Path:
        """Return the report the run wrote for itself."""
        manifest = latest_manifest(path)
        candidates = [path / "report.html", path / "comparison.html"]
        if manifest is not None:
            candidates.append(manifest.parent / "report.html")
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        raise NotListedError


class Handler(BaseHTTPRequestHandler):
    """Answer GET for the addresses of the page, and nothing else."""

    server_version = "edgelab"
    timeout = 30

    def __init__(self, experiments: Experiments, *args: Any) -> None:
        """Keep the runs that may be read."""
        self.experiments = experiments
        super().__init__(*args)

    def do_GET(self) -> None:
        """Serve the page, a run, or 404."""
        port = cast(ThreadingHTTPServer, self.server).server_port
        # Another name resolving to this computer would open it to other sites.
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            self._send(403, "text/plain", b"unknown host name\n")
            return
        path, _, query = self.path.partition("?")
        try:
            self._route(path, {k: v[0] for k, v in parse_qs(query).items()})
        except NotListedError:
            self._send(404, "text/plain", b"not found\n")
        except ConnectionError:
            self.close_connection = True
        except Exception as error:  # a file of another version, or damaged
            self._send(500, "text/plain", f"{error!r}\n".encode())

    def _route(self, path: str, query: dict[str, str]) -> None:
        name = "index.html" if path == "/" else path.removeprefix("/static/")
        if name in TYPES and path in ("/", f"/static/{name}"):
            self._file(static_file(name), TYPES[name], PAGE_POLICY)
            return
        if path == "/api/runs":
            self._json(self.experiments.runs())
            return
        found = RUN.fullmatch(path)
        if found is None:
            raise NotListedError
        run, part = self.experiments.path(found.group(1)), found.group(2)
        if part is None:
            self._json(self.experiments.run(run))
        elif part == "epochs":
            self._json(self.experiments.epochs(run))
        elif part == "resources":
            self._json(self.experiments.resources(run, query.get("node")))
        elif part == "logs":
            self._json(self.experiments.logs(run, query.get("node")))
        else:
            # The report brings its own scripts: they get no access to this page.
            self._file(
                self.experiments.report(run),
                TYPES["index.html"],
                "sandbox allow-scripts",
            )

    def _refuse(self) -> None:
        self._send(405, "text/plain", b"read only\n")

    def __getattr__(self, name: str) -> Any:
        """Refuse every other method, which the base class looks up by name."""
        if name.startswith("do_"):
            return self._refuse
        raise AttributeError(name)

    def _headers(self, status: int, kind: str, size: int, policy: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Security-Policy", policy)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()

    def _send(self, status: int, kind: str, body: bytes) -> None:
        self._headers(status, kind, len(body), PAGE_POLICY)
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, document: Any) -> None:
        body = json.dumps(document, separators=(",", ":"), default=str).encode()
        self._send(200, "application/json", body)

    def _file(self, path: Path, kind: str, policy: str) -> None:
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            self._headers(200, kind, size, policy)
            shutil.copyfileobj(stream, self.wfile)

    def log_message(self, format: str, *args: Any) -> None:
        """Stay quiet: the page asks every two seconds."""


def static_file(name: str) -> Path:
    """Return a part of the page; Plotly's comes from its Python package."""
    if name != "plotly.js":
        return STATIC / name
    package = find_spec("plotly")  # without importing it: this process stays small
    if package is None or package.origin is None:
        raise NotListedError
    return Path(package.origin).parent / "package_data/plotly.min.js"


def create_server(root: Path, port: int = 8765) -> ThreadingHTTPServer:
    """Return the server, listening on the loopback only."""
    server = ThreadingHTTPServer(
        ("127.0.0.1", port), partial(Handler, Experiments(root))
    )
    server.daemon_threads = True
    return server


def _cpus(text: str) -> set[int]:
    return {int(number) for number in text.split(",")}


def main(argv: list[str] | None = None) -> None:
    """Serve until interrupted, giving way to the experiment it watches."""
    parser = argparse.ArgumentParser(prog="edgelab web", allow_abbrev=False)
    workspace = Path(os.environ.get("NANOLAB_WORKSPACE") or ".")
    parser.add_argument("--root", type=Path, default=workspace / "runs")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--cpus", type=_cpus, help="run only here, for example 0,1")
    options = parser.parse_args(argv)
    if not options.root.is_dir():
        parser.error(f"no such folder: {options.root}")
    os.nice(10)
    if options.cpus:
        try:
            os.sched_setaffinity(0, options.cpus)
        except OSError as error:
            parser.error(f"--cpus: {error}")
    _, most = resource.getrlimit(resource.RLIMIT_DATA)
    limit = MEMORY_BYTES if most < 0 else min(MEMORY_BYTES, most)
    resource.setrlimit(resource.RLIMIT_DATA, (limit, most))
    try:
        server = create_server(options.root, options.port)
    except OSError as error:
        parser.error(f"port {options.port}: {error}")
    print(f"EdgeLab is on http://127.0.0.1:{server.server_port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
