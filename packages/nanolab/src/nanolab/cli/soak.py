"""Soak-specific input, outcome and offline command guards."""

import json
from pathlib import Path
from typing import cast

import typer

from nanolab.runner.soak import terminal_status
from nanolab.tasks.soak.evaluate import combine_results, evaluate_run
from nanolab.tasks.soak.models import Status
from nanolab.tasks.soak.report import write_report

_EXIT_CODES = {  # nosec B105
    "PASS": 0,
    "FAIL": 1,
    "INCONCLUSIVE": 2,
    "ABORTED": 130,
}


def soak_exit_code(status: Status) -> int:
    """Map a terminal soak status onto this command's exit code."""
    return _EXIT_CODES[status]


def install_soak_commands(app: typer.Typer) -> None:
    """Register the offline soak commands on the product CLI."""

    @app.command("soak-evaluate")
    def soak_evaluate(
        run_dir: Path = typer.Argument(..., exists=True, file_okay=False),  # noqa: B008
        attribution: Path | None = typer.Option(  # noqa: B008
            None, "--attribution", exists=True, dir_okay=False
        ),
    ) -> None:
        results = evaluate_run(run_dir, attribution)
        # The documented input is <run>/evidence; the terminal sits at <run>.
        terminal_root = (
            run_dir.parent
            if run_dir.name == "evidence" and not (run_dir / "terminal.json").exists()
            else run_dir
        )
        aborted = terminal_status(terminal_root) == "ABORTED"
        path = write_report(run_dir, results, aborted)
        status = _report_status(path, combine_results(results, aborted))
        typer.echo(f"{status}: {path}")
        raise typer.Exit(soak_exit_code(status))


def _report_status(path: Path, combined: Status) -> Status:
    """Print what the report records: it may downgrade the combined verdict."""
    try:
        recorded = json.loads(path.read_text(encoding="utf-8")).get("status")
    except (OSError, ValueError, AttributeError):
        recorded = None
    if recorded in _EXIT_CODES:
        return cast(Status, recorded)
    # An unreadable report cannot vouch for a PASS.
    return "INCONCLUSIVE" if combined == "PASS" else combined
