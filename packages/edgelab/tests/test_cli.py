"""The `edgelab` command: the options of the scripts it replaced, and frozen runs."""

import argparse
import json
import signal
import subprocess
import sys
import time
from importlib.resources import files
from pathlib import Path

import pytest

from edgelab import app

RECORDED = json.loads(
    (Path(__file__).parent / "fixtures/command-options.json").read_text()
)
EDGELAB = [sys.executable, "-c", "from edgelab.app import main; main()"]


def describe(parser):
    """Return a parser's options, and those of its subcommands."""
    commands = [
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    ]
    result = {
        "options": sorted(
            "/".join(action.option_strings) or action.dest
            for action in parser._actions
            if action not in commands and not isinstance(action, argparse._HelpAction)
        )
    }
    for command in commands:
        result |= {name: describe(child) for name, child in command.choices.items()}
    return result


class ParsedError(Exception):
    """Raised in place of parsing, with the parser."""


@pytest.mark.parametrize("command", RECORDED)
def test_each_command_keeps_the_options_of_its_script(monkeypatch, command):
    def parse(self, *_args):
        raise ParsedError(self)

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", parse)
    monkeypatch.setattr(sys, "argv", ["edgelab", command])
    with pytest.raises(ParsedError) as seen:
        app.main()
    assert describe(seen.value.args[0]) == RECORDED[command]


def test_every_command_is_one_of_the_scripts_or_replaces_nanolab():
    assert set(app.COMMANDS) == {*RECORDED, "plan", "run"}


@pytest.mark.parametrize(
    ("arguments", "code", "stream"),
    [([], 0, "stdout"), (["--help"], 0, "stdout"), (["unknown"], 2, "stderr")],
)
def test_the_commands_are_listed(arguments, code, stream):
    result = subprocess.run(
        [*EDGELAB, *arguments], capture_output=True, text=True, check=False
    )
    assert result.returncode == code
    listed = getattr(result, stream)
    assert all(f"  {name}" in listed for name in app.COMMANDS)


def test_a_usage_error_names_the_command():
    result = subprocess.run(
        [*EDGELAB, "tune", "--unknown"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 2
    assert "usage: edgelab tune" in result.stderr


@pytest.fixture
def freeze(tmp_path):
    """Return a freeze whose package only reports which code was imported."""
    package = tmp_path / "freeze/package/edgelab"
    package.mkdir(parents=True)
    source = files("edgelab").joinpath("commands/observe.py")
    (tmp_path / "freeze/source-used.py").write_bytes(source.read_bytes())
    return tmp_path / "freeze"


@pytest.mark.parametrize("command", ["run", "smoke"])
def test_a_frozen_run_imports_the_frozen_package(freeze, tmp_path, command):
    (freeze / "package/edgelab/__init__.py").write_text(
        "import sys; print(__file__); sys.exit(7)"
    )
    result = subprocess.run(
        [*EDGELAB, "observe", command, str(freeze), str(tmp_path / "out")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 7, result.stderr
    assert result.stdout.strip() == str(freeze / "package/edgelab/__init__.py")


def test_an_interrupt_reaches_the_frozen_run(freeze, tmp_path):
    (freeze / "package/edgelab/__init__.py").write_text(
        "import sys, time\n"
        "print('started', flush=True)\n"
        "try:\n"
        "    time.sleep(30)\n"
        "except KeyboardInterrupt:\n"
        "    print('interrupted', flush=True); sys.exit(130)\n"
    )
    process = subprocess.Popen(
        [*EDGELAB, "observe", "run", str(freeze), str(tmp_path / "out")],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    assert process.stdout.readline() == "started\n"
    time.sleep(0.1)
    process.send_signal(signal.SIGINT)
    output, _ = process.communicate(timeout=10)
    assert (output, process.returncode) == ("interrupted\n", 130)


def test_a_freeze_without_its_entrypoint_is_refused(tmp_path):
    result = subprocess.run(
        [*EDGELAB, "observe", "run", str(tmp_path), str(tmp_path / "out")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "source-used.py does not exist" in result.stderr
