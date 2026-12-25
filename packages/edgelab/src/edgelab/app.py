"""The `edgelab` command: it finds a subcommand and passes on its arguments."""

from __future__ import annotations

import sys
from importlib import import_module

COMMANDS = {
    "plan": ("edgelab.commands.run", "plan", "print the steps of a scenario"),
    "run": ("edgelab.commands.run", "run", "run a scenario and write its evidence"),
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
    sys.exit(getattr(import_module(module), function)(arguments[1:]))
