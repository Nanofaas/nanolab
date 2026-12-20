"""Typer application behind the ``nanolab`` console script."""

from __future__ import annotations

import sys

import typer
from rich.traceback import install as install_rich_tracebacks

from nanolab.cli.calibration import install_calibration_commands
from nanolab.cli.comparison import register as install_comparison_commands
from nanolab.cli.conformance import conformance
from nanolab.cli.product import install_product_commands
from nanolab.cli.release import install_release_commands
from nanolab.tui.app import NanofaasTUI
from nanolab.tui.setup import setup_ui

app = typer.Typer(
    help="Control plane orchestration product for building, test, and reporting."
)


def _launch_tui() -> None:

    setup_ui()
    NanofaasTUI().run()


@app.command("tui")
def tui() -> None:
    """Launch the interactive Rich TUI."""
    _launch_tui()


app.command("conformance")(conformance)
install_calibration_commands(app)
install_product_commands(app)
install_release_commands(app)
install_comparison_commands(app)


def main() -> None:
    """Run the CLI, or the TUI when invoked with no arguments at all."""
    install_rich_tracebacks(show_locals=False)
    if len(sys.argv) == 1:
        _launch_tui()
        return
    setup_ui()
    app()


if __name__ == "__main__":
    main()
