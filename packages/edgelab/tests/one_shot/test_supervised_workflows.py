"""`edgelab run` supervises every workflow as an observation is supervised."""

import json
import os
import signal
import time

import pytest
from nanolab.api import resource_of
from sonata_engine import Task, TaskOutcome, Workflow

from edgelab.commands import run as command
from edgelab.one_shot.supervision import CampaignSupervision

WORKFLOWS = ["calibration", "qualification", "experiment"]


class Measure(Task[None]):
    title = "Measure"

    def __init__(self, action):
        self.action = action

    def run(self, inputs):
        self.action()
        return TaskOutcome()


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Run one workflow whose plan is a single machine and `action`."""
    live = []
    nanofaas = tmp_path / "nanofaas"
    nanofaas.mkdir()
    for marker in ("build.gradle", "settings.gradle"):
        (nanofaas / marker).touch()
    monkeypatch.setenv("NANOFAAS_ROOT", str(nanofaas))
    monkeypatch.setattr(
        "edgelab.plans.fingerprint_document", lambda: {"development": False}
    )
    monkeypatch.setattr(
        "edgelab.plans._with_queue_logger", lambda scenario, _: scenario
    )

    def go(name, action, *flags):
        def build(_config, _environment, *, supervision, **_kwargs):
            assert isinstance(supervision, CampaignSupervision)
            machine = resource_of(
                "VM", lambda _: live.append("vm"), lambda *_: live.remove("vm")
            )
            workflow = Workflow("one-shot-" + name)
            workflow.add(Measure(action), requires=(machine,))
            return workflow

        monkeypatch.setattr(f"edgelab.plans.{name}.build_one_shot_{name}_plan", build)
        command.run(
            [
                f"one-shot-{name}.yaml",
                *("--environment", "multipass-one-shot.yaml.example"),
                *("--run-dir", str(tmp_path / "run"), "--display", "none"),
                *flags,
            ]
        )

    return go, live


def read(directory, name="status.json"):
    return json.loads((directory / name).read_text())


@pytest.mark.parametrize("name", WORKFLOWS)
def test_a_finished_run_leaves_a_complete_status(tmp_path, start, name):
    go, live = start
    go(name, lambda: None)
    status = read(tmp_path / "run")
    assert (status["state"], status["exitCode"]) == ("completed", 0)
    assert read(tmp_path / "run", "run-metadata.json")["status"] == "passed"
    assert live == []


@pytest.mark.parametrize("name", WORKFLOWS)
def test_an_interrupted_run_releases_and_keeps_the_cause(tmp_path, start, name):
    go, live = start

    def interrupted():
        assert live == ["vm"]
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(5)

    with pytest.raises(SystemExit) as stopped:
        go(name, interrupted)
    assert stopped.value.code == 130
    status = read(tmp_path / "run")
    assert status["state"] == "failed"
    assert status["cause"]
    metadata = read(tmp_path / "run", "run-metadata.json")
    assert (metadata["status"], metadata["error"]) == ("failed", status["cause"])
    assert live == []


def test_an_archive_holds_the_whole_run(tmp_path, start):
    go, _ = start
    go("calibration", lambda: None, "--archive", str(tmp_path / "archive"))
    status = read(tmp_path / "archive")
    assert (status["state"], status["archiveVerified"]) == ("completed", True)
    assert read(tmp_path / "archive", "run-metadata.json")["status"] == "passed"


def test_an_existing_archive_is_refused_before_anything_starts(tmp_path, start, capsys):
    go, _ = start
    (tmp_path / "archive").mkdir()
    with pytest.raises(SystemExit) as refused:
        go(
            "calibration",
            lambda: pytest.fail("must not start"),
            *("--archive", str(tmp_path / "archive")),
        )
    assert refused.value.code == 2
    assert "archive destination already exists" in capsys.readouterr().err


def manifest(mode, epoch_count=100):
    return {
        "mode": mode,
        "period_seconds": 60,
        "parameters": {
            "logicalSchedule": {
                "anchorMonotonicSeconds": time.monotonic() - 90,
                "epochCount": epoch_count,
            },
            "functions": {"work": {}},
        },
    }


def test_the_status_follows_the_repetition_being_measured(tmp_path):
    supervision = CampaignSupervision(tmp_path, cadence=0.01, presentation=None)
    seen = []

    def heartbeat():
        rows = (tmp_path / "supervision.jsonl").read_text().splitlines()
        return json.loads(rows[-1]).get("observation")

    def measure():
        for number, mode in enumerate(("oracle", "ewma")):
            directory = tmp_path / f"rep-0-{mode}"
            directory.mkdir()
            path = directory / "manifest.json"
            path.write_text(json.dumps(manifest(mode)))
            os.utime(path, (number + 1, number + 1))
            deadline = time.monotonic() + 5
            while (heartbeat() or {}).get("mode") != mode:
                assert time.monotonic() < deadline
                time.sleep(0.01)
            seen.append(heartbeat())

    supervision.run(measure)
    assert [(row["repetition"], row["epoch"]) for row in seen] == [
        ("rep-0-oracle", 1),
        ("rep-0-ewma", 1),
    ]


def test_a_target_retired_on_one_supervisor_is_kept_on_the_next(tmp_path):
    """Two repetitions name their targets alike, each on its own supervisor."""

    class Client:
        url, timeout = "http://127.0.0.1:1", 0.0

        def __init__(self, reachable):
            self.reachable, self.deleted = reachable, []

        def status(self):
            from datetime import UTC, datetime

            now = datetime.now(UTC).isoformat()
            return {"checkedAt": now, "state": "ok", "targets": {}, "anomalies": []}

        def put(self, *_args, **_kwargs):
            pass

        def delete(self, name):
            if not self.reachable:
                raise OSError("unreachable")
            self.deleted.append(name)

    supervision = CampaignSupervision(tmp_path, presentation=None)
    supervision.attach(Client(False), tolerated_seconds=30)
    supervision.remote_names.add("running.control-plane.edge-1")
    supervision.unwatch("running.control-plane.edge-1")
    following = Client(True)
    supervision.attach(following, tolerated_seconds=30)
    supervision._poll_workbench()
    assert following.deleted == []


def test_the_status_names_the_metric_and_log_services_while_they_run(tmp_path):
    supervision = CampaignSupervision(tmp_path, presentation=None)
    seen = []

    def measure():
        seen.append(read(tmp_path)["endpoints"])
        supervision.announce(prometheus="http://127.0.0.1:9090", loki=None)
        seen.append(read(tmp_path)["endpoints"])
        supervision.announce(prometheus=None, loki=None)

    supervision.run(measure)
    nothing = {"prometheus": None, "loki": None}
    assert seen == [nothing, {"prometheus": "http://127.0.0.1:9090", "loki": None}]
    assert read(tmp_path)["endpoints"] == nothing
