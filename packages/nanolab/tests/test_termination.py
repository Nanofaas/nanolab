"""A stopped run releases what it owns: real processes, real signals."""

import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

import pytest

_RUN = """
import sys, time
from sonata_engine import Task, TaskOutcome, Workflow
import nanolab.app.main as main_module
from nanolab.tasks.resource_tasks import resource_of

class Wait(Task[None]):
    title = "Wait"
    def run(self, inputs):
        print("running", flush=True)
        time.sleep(30)
        return TaskOutcome(value=None)

def release(_inputs, _value):
    print("releasing", flush=True)
    time.sleep(1)
    print("released", flush=True)

@main_module.app.command("hold")
def hold():
    workflow = Workflow(workflow_id="hold")
    owned = resource_of("Own", lambda _: None, release)
    workflow.add(Wait(), requires=(owned,))
    workflow.run()

sys.argv = ["nanolab", "hold"]
main_module.main()
"""


@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGHUP])
def test_a_terminated_run_releases_what_it_owns(sent: signal.Signals) -> None:
    """`kill`, `timeout` and a cancelled CI job left servers and machines running."""
    process = subprocess.Popen(
        [sys.executable, "-c", _RUN], stdout=subprocess.PIPE, text=True
    )
    assert process.stdout is not None
    assert process.stdout.readline() == "running\n"
    process.send_signal(sent)
    assert process.stdout.readline() == "releasing\n"
    process.send_signal(sent)  # an impatient second signal must not cut the release

    output, _ = process.communicate(timeout=20)

    assert output == "released\n"
    assert process.returncode == 128 + sent


_COMMAND = """
import sys
from sonata_engine import Task, TaskOutcome, Workflow
from sonata_tasks.shell import SubprocessShell
from nanolab.app import main as main_module

class Build(Task[None]):
    title = "Build"
    def run(self, inputs):
        show = lambda _stream, line: print(line, flush=True)
        shell = SubprocessShell(output_listener=show)
        shell.run(["sh", "-c", "sleep 30 & echo $$ $!; wait"])
        return TaskOutcome(value=None)

@main_module.app.command("build")
def build():
    workflow = Workflow(workflow_id="build")
    workflow.add(Build())
    workflow.run()

sys.argv = ["nanolab", "build"]
main_module.main()
"""


def test_a_terminated_run_stops_the_command_it_was_running() -> None:
    """Ctrl-C reaches the whole foreground group; `kill` reaches only NanoLab.

    The command's own workers count too: Ansible's outlived it, holding an SSH
    session to a machine that was already gone.
    """
    process = subprocess.Popen(
        [sys.executable, "-c", _COMMAND], stdout=subprocess.PIPE, text=True
    )
    assert process.stdout is not None
    running = [int(pid) for pid in process.stdout.readline().split()]
    process.send_signal(signal.SIGTERM)
    process.wait(timeout=20)
    try:
        deadline = time.monotonic() + 5
        while (left := [pid for pid in running if Path(f"/proc/{pid}").exists()]) and (
            time.monotonic() < deadline
        ):
            time.sleep(0.05)
        assert left == []
    finally:
        process.stdout.close()
        for pid in running:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


_SLOW_COMMAND = """
import sys
from pathlib import Path
from sonata_engine import Task, TaskOutcome, Workflow
from sonata_tasks.shell import SubprocessShell
from nanolab.app import main as main_module

ended = Path(sys.argv[1])

class Deploy(Task[None]):
    title = "Deploy"
    def run(self, inputs):
        show = lambda _stream, line: print(line, flush=True)
        stop = f"trap 'sleep 1; touch {ended}; exit' INT TERM"
        wait = "for _ in $(seq 300); do sleep 0.1; done"
        try:
            SubprocessShell(output_listener=show).run(
                ["sh", "-c", f"{stop}; echo running; {wait}"]
            )
        finally:
            print("cleanup after" if ended.exists() else "cleanup during", flush=True)
        return TaskOutcome(value=None)

@main_module.app.command("deploy")
def deploy():
    workflow = Workflow(workflow_id="deploy")
    workflow.add(Deploy())
    workflow.run()

sys.argv = ["nanolab", "deploy"]
main_module.main()
"""


@pytest.mark.parametrize("sent", [signal.SIGINT, signal.SIGTERM])
def test_cleanup_waits_for_the_interrupted_command_to_end(
    sent: signal.Signals, tmp_path: Path
) -> None:
    """A `docker compose up` still creating containers outran its own `down`."""
    process = subprocess.Popen(
        [sys.executable, "-c", _SLOW_COMMAND, str(tmp_path / "ended")],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    assert process.stdout is not None
    assert process.stdout.readline() == "running\n"
    if sent is signal.SIGINT:
        os.killpg(process.pid, sent)  # as the terminal does
    else:
        process.send_signal(sent)

    output, _ = process.communicate(timeout=20)

    assert "cleanup after" in output
