"""Replay a recorded run into a new folder, to see the page live without machines.

python packages/edgelab/tests/web/replay.py SOURCE DESTINATION --speed 60
"""

import argparse
import contextlib
import heapq
import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

from edgelab.one_shot.recording import CampaignRecorder


def rows(path: Path, when) -> Iterator[tuple[float, str, str]]:
    """Yield each line with the moment it was written; keep the file's order."""
    last = 0.0
    if not path.exists():
        return
    with path.open() as stream:
        for line in stream:
            # k6 ends its rows with a summary in plain text.
            with contextlib.suppress(json.JSONDecodeError):
                last = max(last, when(json.loads(line)))
            yield last, path.name, line


def moment(name: str):
    return lambda row: datetime.fromisoformat(row[name]).timestamp()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--speed", type=float, default=60)
    parser.add_argument("--skip", type=float, default=0, help="recorded seconds")
    options = parser.parse_args()
    options.destination.mkdir()
    manifest = json.loads((options.source / "manifest.json").read_text())
    anchor = datetime.fromisoformat(manifest["anchor"]).timestamp()
    period = manifest["period_seconds"]
    recorded = heapq.merge(
        rows(options.source / "supervision.jsonl", moment("atUtc")),
        rows(options.source / "progress.jsonl", moment("atUtc")),
        rows(options.source / "generator.jsonl", moment("time")),
        rows(options.source / "epochs.jsonl", lambda r: anchor + r["epoch"] * period),
    )
    recorder = CampaignRecorder(options.destination)
    streams = {}
    first = started = shown = None
    status = {"state": "running", "phase": "initialization", "anomalies": []}
    for at, name, line in recorded:
        if first is None or started is None:
            first, started = at, time.monotonic() - options.skip / options.speed
            shifted = datetime.now(UTC) + timedelta(
                seconds=(anchor - at - options.skip) / options.speed
            )
            manifest |= {
                "anchor": shifted.isoformat(),
                "period_seconds": period / options.speed,
            }
            path = options.destination / "manifest.json"
            path.write_text(json.dumps(manifest))
        wait = (at - first) / options.speed - (time.monotonic() - started)
        if wait > 0:
            for stream in streams.values():
                stream.flush()
            time.sleep(wait)
        if name not in streams:
            streams[name] = (options.destination / name).open("a")
        streams[name].write(line)
        if name == "supervision.jsonl":
            row = json.loads(line)
            status["observation"] = row.get("observation") or status.get("observation")
            status["phase"] = row.get("title") or status["phase"]
        if shown is None or time.monotonic() - shown > 1:
            shown = time.monotonic()
            recorder.write_status(status | {"atUtc": datetime.now(UTC).isoformat()})
    recorder.write_status(
        status | {"state": "completed", "atUtc": datetime.now(UTC).isoformat()}
    )


if __name__ == "__main__":
    main()
