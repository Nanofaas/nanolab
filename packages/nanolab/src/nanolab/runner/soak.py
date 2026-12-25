"""The soak rules every entry point applies: options, run directory, verdict."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, cast

from nanolab.application.run_options import RunOptions
from nanolab.config.environment import EnvironmentConfig
from nanolab.config.scenario import ScenarioConfig

if TYPE_CHECKING:
    from nanolab.tasks.soak.models import Status

_METADATA = {
    "PASS": "passed",  # nosec B105 - result status, not a credential
    "FAIL": "failed",
    "INCONCLUSIVE": "inconclusive",
    "ABORTED": "aborted",
}


def validate_soak_selection(
    *, resume: bool, only: str | None, start: str | None, until: str | None
) -> None:
    """Refuse a partial or resumed soak: the measurement needs its whole lifetime."""
    if resume or any(value is not None for value in (only, start, until)):
        raise ValueError(
            "soak requires its complete uninterrupted lifetime; resume/partial "
            "selection is unsupported; use soak-evaluate for saved evidence"
        )


def check_soak_options(
    scenario: ScenarioConfig,
    environment: EnvironmentConfig,
    options: RunOptions,
) -> None:
    """Refuse the options a soak, which owns its lifetime and endpoints, cannot take."""
    validate_soak_selection(
        resume=options.resume,
        only=options.only,
        start=options.start,
        until=options.until,
    )
    if scenario.backend == "container" and environment.provider != "local":
        raise ValueError("soak currently requires a local container environment")
    if scenario.backend == "containerd" and (options.keep or options.teardown):
        raise ValueError(
            "containerd soak requires automatic owned cleanup; "
            "--keep and --teardown are unsupported"
        )
    if options.external_urls:
        raise ValueError(
            "soak owns its endpoints; external URL overrides are unsupported"
        )


def require_unused_run_dir(run_dir: Path) -> None:
    """Refuse a run directory that already holds evidence."""
    if run_dir.is_symlink() or (
        run_dir.exists() and (not run_dir.is_dir() or any(run_dir.iterdir()))
    ):
        raise ValueError(f"soak run directory already contains evidence: {run_dir}")


def terminal_status(run_dir: Path | None) -> Status:
    """Read the persisted terminal status; anything unreadable is INCONCLUSIVE."""
    if run_dir is None:
        return "INCONCLUSIVE"
    path = run_dir / "terminal.json"
    try:
        if path.is_symlink():
            return "INCONCLUSIVE"
        with path.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            return "INCONCLUSIVE"
        terminal = json.loads(raw)
        if (
            isinstance(terminal, dict)
            and terminal.get("schema") == "nanolab-soak-v1"
            and terminal.get("status") in _METADATA
        ):
            return cast("Status", terminal["status"])
    except (OSError, ValueError, TypeError):
        pass
    return "INCONCLUSIVE"


def soak_metadata_status(run_dir: Path | None, *, aborted: bool = False) -> str:
    """Render the terminal status as the word run metadata records."""
    return _METADATA["ABORTED" if aborted else terminal_status(run_dir)]
