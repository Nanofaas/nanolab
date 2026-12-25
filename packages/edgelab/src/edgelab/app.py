"""The `edgelab` command: it finds a subcommand and passes on its arguments."""

from __future__ import annotations

import sys
from importlib import import_module

COMMANDS = {
    "plan": ("edgelab.commands.run", "plan", "print the steps of a scenario"),
    "run": ("edgelab.commands.run", "run", "run a scenario and write its evidence"),
    "web": ("edgelab.web.server", "main", "follow and compare runs in a browser"),
    "observe": ("edgelab.commands.observe", "launch", "prepare or run an observation"),
    "sequence": ("edgelab.commands.sequence", "main", "run the three observations"),
    "tune": ("edgelab.commands.tune", "main", "find a load for five edges"),
    "tune-multisite": (
        "edgelab.commands.tune_multisite",
        "main",
        "find a load for several sites",
    ),
    "rewindow": ("edgelab.commands.rewindow", "main", "derive one-minute epochs"),
    "forecast-replay": (
        "edgelab.commands.forecast_replay",
        "main",
        "replay a forecast on recorded arrivals",
    ),
    "compare": ("edgelab.commands.compare", "main", "compare runs with a reference"),
    "compare-model": (
        "edgelab.commands.compare_model",
        "main",
        "compare a run with its model",
    ),
    "function-memory": (
        "edgelab.commands.function_memory",
        "main",
        "write a scenario with per-function memory",
    ),
    "logging-overhead": (
        "edgelab.commands.logging_overhead",
        "main",
        "measure what logging costs",
    ),
}


def main() -> None:
    """Run the subcommand named first, or list them all."""
    arguments = sys.argv[1:]
    if not arguments or arguments[0] not in COMMANDS:
        asked = arguments and arguments[0] not in ("-h", "--help")
        lines = [f"  {name:<18}{text}" for name, (_, _, text) in COMMANDS.items()]
        print(
            "usage: edgelab COMMAND ...\n\n" + "\n".join(lines),
            file=sys.stderr if asked else sys.stdout,
        )
        raise SystemExit(2 if asked else 0)
    module, function, _ = COMMANDS[arguments[0]]
    sys.argv[:] = [f"edgelab {arguments[0]}", *arguments[1:]]  # named in usage errors
    sys.exit(getattr(import_module(module), function)(arguments[1:]))
