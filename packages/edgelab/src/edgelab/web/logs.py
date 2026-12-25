"""Log lines of one node, from Loki while the run lasts, then from its files."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from edgelab.one_shot.queries import log_query
from edgelab.one_shot.recording import latest_manifest
from edgelab.web.services import Service, UnavailableError

MOST_LINES = 1000
EXPORT_BYTES = 64 * 1024 * 1024
TAIL_BYTES = 2 * 1024 * 1024


class UnknownNodeError(ValueError):
    """The run has no node of that name."""


def log_lines(
    run: Path, endpoints: dict[str, Any], *, live: bool, node: str, limit: int = 200
) -> dict[str, Any]:
    """Return the newest lines, oldest first, or say why there are none."""
    manifest = latest_manifest(run)
    nodes = json.loads(manifest.read_bytes()).get("nodes", []) if manifest else []
    if manifest is None or node not in nodes:
        raise UnknownNodeError(f"unknown node: {node}")
    directory = manifest.parent
    limit = max(1, min(limit, MOST_LINES))
    try:
        if live:
            asked = {
                "query": log_query(node, directory.name),
                "limit": limit,
                "direction": "backward",
            }
            streams = Service("Loki", endpoints.get("loki")).ask(
                "/loki/api/v1/query_range", asked
            )
            source, lines = "loki", _from_streams(streams)
        else:
            source, lines = "file", _from_files(directory, node)
    except UnavailableError as error:
        return {"source": "unavailable", "reason": str(error), "lines": []}
    return {"source": source, "reason": None, "lines": lines[-limit:]}


def _from_streams(streams: list[dict[str, Any]]) -> list[dict[str, Any]]:
    values = [(int(at), text) for stream in streams for at, text in stream["values"]]
    return [
        _line(text, datetime.fromtimestamp(at / 1e9, UTC).isoformat())
        for at, text in sorted(values)
    ]


def _from_files(directory: Path, node: str) -> list[dict[str, Any]]:
    exported = directory / "logging" / node / "loki-query.json"
    if exported.is_file() and exported.stat().st_size <= EXPORT_BYTES:
        try:
            return _from_streams(json.loads(exported.read_bytes())["data"]["result"])
        except (KeyError, TypeError, ValueError) as error:
            raise UnavailableError(
                f"{exported.name} could not be read: {error!r}"
            ) from error
    try:
        with (directory / f"{node}-control-plane.log").open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, size - TAIL_BYTES))
            text = stream.read().decode(errors="replace")
    except FileNotFoundError:
        raise UnavailableError("this run recorded no logs for the node") from None
    lines = text.splitlines()
    return [_line(line, None) for line in lines[size > TAIL_BYTES :]]


def _line(text: str, at: str | None) -> dict[str, Any]:
    try:
        row = json.loads(text)
    except ValueError:
        row = None
    if not isinstance(row, dict):
        row = {}
    message = row.get("message") or row.get("log") or text
    return {
        "at": at or row.get("timestamp"),
        "level": row.get("level"),
        "origin": row.get("function") or row.get("service"),
        "text": str(message).rstrip(),
    }
