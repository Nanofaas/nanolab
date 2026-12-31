"""Exercise Sonata's actual acquire and release with small local children."""

import os
import sys
import time
from pathlib import Path

import pytest
from sonata_engine import TaskInputs, Workflow

from nanolab.tasks.control_plane_process import control_plane_process
from nanolab.tasks.resource_tasks import acquire_now, call, release_now


def test_failed_task_reports_a_bounded_sanitized_startup_tail(tmp_path: Path) -> None:
    script = """
import sys
print("old message")
print("x" * 200000, flush=True)
print("Authorization: Bearer private-value", file=sys.stderr)
print("PASSWORD=private-value", file=sys.stderr)
print("\\033[31mError: Unable to access jarfile app.jar\\033[0m", file=sys.stderr)
sys.exit(17)
"""
    resource = control_plane_process(
        title="Acquire local control plane",
        argv=(sys.executable, "-c", script),
        cwd=tmp_path,
        ready=lambda: False,
    )
    workflow = Workflow(workflow_id="failed-startup")
    workflow.add(call("Use process", lambda _: None), requires=(resource,))
    with pytest.raises(RuntimeError) as failure:
        workflow.run()

    message = str(failure.value)
    assert "exited with code 17 before becoming ready" in message
    assert "Error: Unable to access jarfile app.jar" in message
    assert "private-value" not in message
    assert "old message" not in message
    assert "\033" not in message
    assert len(message) < 1500
    assert not list(tmp_path.iterdir())


def test_ready_process_can_keep_writing_until_release(tmp_path: Path) -> None:
    done = tmp_path / "done"
    script = """
from pathlib import Path
import time
print("output" * 100000, flush=True)
Path("done").touch()
time.sleep(8)
"""
    checks = iter((False, True))
    resource = control_plane_process(
        title="Acquire local control plane",
        argv=(sys.executable, "-c", script),
        cwd=tmp_path,
        ready=lambda: next(checks),
    )
    assert resource.always_release
    inputs = TaskInputs.empty()
    process = acquire_now(resource, inputs)
    try:
        deadline = time.monotonic() + 5
        while not done.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert done.exists()
    finally:
        release_now(resource, inputs, process)
    assert process[1].poll() is not None


def test_checkout_path_stays_in_nanolab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NANOFAAS_ROOT", str(tmp_path))
    for role in ("JAVA", "RUST", "FUNCTIONS", "SDKS", "PLATFORM"):
        monkeypatch.setenv(f"NANOFAAS_{role}_ROOT", str(tmp_path))
    monkeypatch.setenv("DOCKER_CONTEXT", "local-test")
    monkeypatch.setenv("NANOFAAS_REGISTRY_PATH", "catalog.json")
    script = """
import os
import time
from pathlib import Path
assert "NANOFAAS_ROOT" not in os.environ
for role in ("JAVA", "RUST", "FUNCTIONS", "SDKS", "PLATFORM"):
    assert f"NANOFAAS_{role}_ROOT" not in os.environ
assert os.environ["DOCKER_CONTEXT"] == "local-test"
assert os.environ["NANOFAAS_REGISTRY_PATH"] == "catalog.json"
Path("ready").touch()
time.sleep(10)
"""
    resource = control_plane_process(
        title="Acquire local control plane",
        argv=(sys.executable, "-c", script),
        cwd=tmp_path,
        ready=(tmp_path / "ready").exists,
    )
    inputs = TaskInputs.empty()
    owned = acquire_now(resource, inputs)
    try:
        assert os.environ["NANOFAAS_ROOT"] == str(tmp_path)
    finally:
        release_now(resource, inputs, owned)


def test_preexisting_listener_is_left_alone(tmp_path: Path) -> None:
    resource = control_plane_process(
        title="Acquire local control plane",
        argv=("must-not-be-launched",),
        cwd=tmp_path,
        ready=lambda: True,
    )
    with pytest.raises(RuntimeError, match="already answering"):
        acquire_now(resource, TaskInputs.empty())
