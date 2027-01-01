"""Typer application behind the ``nanolab`` console script."""

from __future__ import annotations

import os
import signal
import sys
import time
from contextlib import suppress
from pathlib import Path

import typer
from rich.traceback import install as install_rich_tracebacks

from nanolab.cli.calibration import install_calibration_commands
from nanolab.cli.comparison import register as install_comparison_commands
from nanolab.cli.conformance import conformance
from nanolab.cli.distribution import install_distribution_commands
from nanolab.cli.product import install_product_commands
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
install_distribution_commands(app)
install_comparison_commands(app)


def _process(pid: int) -> tuple[str, int, int] | None:
    """Return the state, parent and group of a process, or None once it is gone."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # The command name may hold spaces and brackets; fields follow the last one.
    state, parent, group = stat.rpartition(")")[2].split()[:3]
    return state, int(parent), int(group)


def _running_commands() -> list[int]:
    """List what Ctrl-C reaches besides NanoLab: its descendants in its own group.

    One that has just ended is still listed: it was interrupted all the same.
    """
    pids = [int(entry.name) for entry in Path("/proc").glob("[0-9]*")]
    processes = {pid: found for pid in pids if (found := _process(pid))}
    family = [os.getpid()]
    for parent in family:
        family += [pid for pid, found in processes.items() if found[1] == parent]
    return [pid for pid in family[1:] if processes[pid][2] == os.getpgrp()]


def _stop_running_commands(number: int) -> None:
    """End the interrupted commands, so that cleanup never runs beside them.

    The shell that streams a command's output leaves it running when interrupted:
    a `docker compose up` went on creating containers behind its own `down`.
    """

    def send(sent: int) -> None:
        for pid in commands:
            with suppress(OSError):
                os.kill(pid, sent)

    commands = _running_commands()
    if not commands:
        return
    if number != signal.SIGINT:  # the terminal has already sent that one to them
        send(number)
    deadline = time.monotonic() + 10
    while commands := [pid for pid in commands if (_process(pid) or "Z")[0] != "Z"]:
        if time.monotonic() > deadline:
            send(signal.SIGTERM)
            break
        time.sleep(0.05)
    # ponytail: a daemon still completes a request its client gave up on (0.1 s
    # measured for a container). Nothing reports it, so this only leaves it time.
    time.sleep(2)


def _release_on_interruption() -> None:
    """Turn a request to stop into an exit, which releases what a run owns.

    Python dies at once on SIGTERM and SIGHUP, leaving containers and machines up.
    Only the first one counts, so a repeated signal cannot cut the release.
    """
    stopping = False

    def stop(number: int, _frame: object) -> None:
        nonlocal stopping
        if not stopping:
            stopping = True
            _stop_running_commands(number)
            raise SystemExit(128 + number)

    def interrupt(number: int, _frame: object) -> None:
        _stop_running_commands(number)
        raise KeyboardInterrupt

    for number in (signal.SIGTERM, signal.SIGHUP):
        # `nohup` ignores SIGHUP on purpose.
        if signal.getsignal(number) is signal.SIG_DFL:
            signal.signal(number, stop)
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, interrupt)


def main() -> None:
    """Run the CLI, or the TUI when invoked with no arguments at all."""
    _release_on_interruption()
    install_rich_tracebacks(show_locals=False)
    if len(sys.argv) == 1:
        _launch_tui()
        return
    setup_ui()
    app()


if __name__ == "__main__":
    main()
