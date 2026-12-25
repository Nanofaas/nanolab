"""Find experiments under a folder and summarize each from its own files."""

import hashlib
import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from edgelab.one_shot.recording import latest_manifest

# Three of the supervisor's 5 s heartbeats.
SILENCE = timedelta(seconds=15)
DEPTH = 3
MARKERS = ("status.json", "result.json", "manifest.json")
STATES = ("running", "cleanup", "archiving", "completed", "failed")
LIFECYCLES = {"starting": "running"} | {name: name for name in STATES}
# Evidence takes hundreds of megabytes; its canonical form ends with the verdict.
VERDICT = re.compile(rb'"valid":(true|false),"violations":(\[.*\])\}\s*$', re.DOTALL)
VERDICT_BYTES = 256 * 1024


@dataclass(frozen=True)
class RunRef:
    """One experiment folder and the name used for it in addresses."""

    id: str
    path: Path


def find_runs(root: Path) -> list[RunRef]:
    """Return the experiments under `root`, never following a link."""
    root = root.resolve()

    def search(directory: Path, depth: int) -> Iterator[Path]:
        if depth and any((directory / name).is_file() for name in MARKERS):
            yield directory
        elif depth < DEPTH:
            try:
                children = sorted(os.scandir(directory), key=lambda entry: entry.name)
            except OSError:
                return
            for child in children:
                if child.is_dir(follow_symlinks=False):
                    yield from search(Path(child.path), depth + 1)

    return [
        RunRef(
            hashlib.sha256(str(path.relative_to(root)).encode()).hexdigest()[:12], path
        )
        for path in search(root, 0)
    ]


@lru_cache(maxsize=512)
def _parse(path: Path, _modified: int, _size: int) -> dict[str, Any]:
    document = json.loads(path.read_bytes())
    if not isinstance(document, dict):
        raise ValueError("not an object")
    return document


@lru_cache(maxsize=512)
def _parse_verdict(path: Path, _modified: int, size: int) -> tuple[bool, list[str]]:
    with path.open("rb") as stream:
        stream.seek(max(0, size - VERDICT_BYTES))
        found = VERDICT.search(stream.read())
    if found is None:
        raise ValueError("no verdict at the end")
    return found.group(1) == b"true", json.loads(found.group(2))


def _read(parse, path: Path, problems: list[str]) -> Any:
    """Parse a file again only when it changes; report one that is broken."""
    try:
        found = path.stat()
        return parse(path, found.st_mtime_ns, found.st_size)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        problems.append(f"{path.name}: {error}")
        return None


def read_document(path: Path, problems: list[str]) -> dict[str, Any]:
    """Return a JSON object, empty when the file is missing or broken."""
    return _read(_parse, path, problems) or {}


def _first_row(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as stream:
            row = json.loads(stream.readline())
    except (OSError, ValueError):
        return {}
    return row if isinstance(row, dict) else {}


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _workflow(path: Path) -> str | None:
    name = _first_row(path / "workflow.jsonl").get("workflow_id")
    # An observation keeps no journal, but always records its stages.
    if name is None and (path / "progress.jsonl").exists():
        return "one-shot-observation"
    return name


def _validity(path: Path, problems: list[str]) -> tuple[str, list[str]]:
    """Judge the whole run: every repetition must have valid evidence."""
    repetitions = sorted(
        manifest.parent for manifest in path.glob("rep-*-*/manifest.json")
    )
    verdicts = {
        directory: _read(_parse_verdict, directory / "evidence.json", problems)
        for directory in repetitions or [path]
    }
    violations = [
        (f"{directory.name}: " if repetitions else "") + violation
        for directory, verdict in verdicts.items()
        if verdict is not None
        for violation in verdict[1]
    ]
    if any(verdict is not None and not verdict[0] for verdict in verdicts.values()):
        return "invalid", violations
    if None in verdicts.values():
        return "not-evaluated", violations
    return "valid", violations


def summarize(path: Path, now: datetime) -> dict[str, Any]:
    """Describe a run as its files do; what is missing stays `None`."""
    problems: list[str] = []
    status = read_document(path / "status.json", problems)
    manifest_path = latest_manifest(path)
    manifest = read_document(manifest_path, problems) if manifest_path else {}
    repetition = manifest_path.parent if manifest_path else path
    repeated = repetition != path
    parameters = manifest.get("parameters") or {}
    observation = status.get("observation") or {}
    signal = _time(status.get("atUtc"))
    if status and signal is None:
        problems.append("status.json: no valid time")
    lifecycle = LIFECYCLES.get(status.get("state", ""), "unknown")
    if lifecycle in {"running", "cleanup"} and (
        signal is None or now - signal > SILENCE
    ):
        lifecycle = "no-signal"
    epoch_count = (parameters.get("logicalSchedule") or {}).get("epochCount")
    anchor, period = _time(manifest.get("anchor")), manifest.get("period_seconds")
    ends = (
        anchor + timedelta(seconds=epoch_count * period)
        if anchor and period and epoch_count
        else None
    )
    validity, violations = _validity(path, problems)
    return {
        "name": path.name,
        "workflow": _workflow(path),
        "mode": manifest.get("mode") or observation.get("mode"),
        # Mode, plan and counts are those of one repetition, the latest.
        "repetition": repetition.name if repeated else None,
        "repetitions": len(list(path.glob("rep-*-*/manifest.json"))) if repeated else 0,
        "lifecycle": lifecycle,
        "phase": observation.get("phase") or status.get("phase"),
        "epoch": observation.get("epoch"),
        "epochCount": epoch_count,
        "startedAt": _first_row(path / "supervision.jsonl").get("atUtc"),
        "endsAt": ends.isoformat() if ends else None,
        "lastSignalAt": signal.isoformat() if signal else None,
        "cause": status.get("cause"),
        "anomalies": status.get("anomalies") or [],
        "validity": validity,
        "violations": violations,
        # Only a scientific experiment requires, and verifies, a qualification.
        "qualified": manifest.get("purpose") == "scientific-experiment"
        and parameters.get("scientificQualified", True) is True,
        "problems": problems,
    }
