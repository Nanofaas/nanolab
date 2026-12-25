import json
import os
import signal
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread

import pytest

from edgelab.web.runs import find_runs
from edgelab.web.server import create_server


@pytest.fixture
def server(oracle_run, failed_run):
    """Serve both sample runs on a free port."""
    created = create_server(oracle_run.parent, 0)
    Thread(target=created.serve_forever, args=(0.01,), daemon=True).start()
    yield created
    created.shutdown()
    created.server_close()


class Answer:
    def __init__(self, response):
        self.status, self.headers = response.status, response.headers
        self.body = response.read()

    def json(self):
        return json.loads(self.body)


def get(server, path, *, method="GET", host=None):
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    connection.putrequest(method, path, skip_host=True)
    connection.putheader("Host", host or f"127.0.0.1:{server.server_port}")
    connection.endheaders()
    answer = Answer(connection.getresponse())
    connection.close()
    return answer


def address(server, run: Path, rest=""):
    [found] = [ref for ref in find_runs(run.parent) if ref.path == run.resolve()]
    return f"/api/runs/{found.id}{rest}"


def test_the_list_summarizes_every_run(server):
    runs = get(server, "/api/runs").json()
    assert {run["name"]: run["lifecycle"] for run in runs} == {
        "oracle": "completed",
        "failed": "failed",
    }
    assert all(len(run["id"]) == 12 for run in runs)


def test_a_run_shows_its_plan_its_requests_and_its_events(server, oracle_run):
    shown = get(server, address(server, oracle_run)).json()
    assert shown["summary"]["validity"] == "invalid"
    assert [node["id"] for node in shown["nodes"]][-1] == "cloud"
    assert shown["plan"]["epoch"] == 1
    assert shown["requests"]["settled"]["errors"] == 1886
    assert shown["behind"] is False
    kinds = [event["kind"] for event in shown["events"]]
    assert "schedule-frozen" in kinds and "heartbeat" not in kinds
    assert len(kinds) <= 50
    times = [event["at"] for event in shown["events"]]
    assert times == sorted(times)


def test_requests_are_provisional_until_the_evidence_exists(server, oracle_run):
    (oracle_run / "report.json").unlink()
    shown = get(server, address(server, oracle_run)).json()["requests"]
    assert shown["settled"] is None
    assert shown["provisional"]["sent"] > 0


def test_new_rows_are_added_to_what_was_read(server, oracle_run):
    (oracle_run / "report.json").unlink()
    path = address(server, oracle_run)
    before = get(server, path).json()
    assert get(server, path).json()["requests"] == before["requests"]
    rows = (oracle_run / "generator.jsonl").read_text()
    with (oracle_run / "generator.jsonl").open("a") as stream:
        stream.write(rows)
    after = get(server, path).json()["requests"]["provisional"]["sent"]
    assert after == 2 * before["requests"]["provisional"]["sent"]


def test_a_run_without_files_yet_is_still_shown(server, failed_run):
    shown = get(server, address(server, failed_run)).json()
    assert (shown["plan"], shown["nodes"]) == (None, [])
    # Nothing is known about requests: that is not zero requests.
    assert shown["requests"] == {"settled": None, "provisional": None}
    assert shown["events"]


def test_the_epochs_are_all_there(server, oracle_run):
    epochs = get(server, address(server, oracle_run, "/epochs")).json()
    assert [epoch["epoch"] for epoch in epochs] == [0, 1]


def test_containers_are_sent_only_for_the_node_that_is_open(server, oracle_run):
    path = address(server, oracle_run, "/resources")
    shown = get(server, path).json()["nodes"]
    assert shown["edge-1"]["cpu"] and "containers" not in shown["edge-1"]
    shown = get(server, path + "?node=edge-1").json()["nodes"]
    assert shown["edge-1"]["containers"] and "containers" not in shown["cloud"]


def test_the_log_of_a_node_is_served(server, oracle_run):
    path = address(server, oracle_run, "/logs")
    assert get(server, path + "?node=edge-1").json()["lines"]
    assert get(server, path + "?node=other").status == 404
    assert get(server, path).status == 404


def test_the_report_runs_in_a_sandbox(server, oracle_run, failed_run):
    (oracle_run / "report.html").write_text("<p>report</p>")
    answer = get(server, address(server, oracle_run, "/report"))
    assert (answer.status, answer.body) == (200, b"<p>report</p>")
    assert answer.headers["Content-Security-Policy"] == "sandbox allow-scripts"
    assert get(server, address(server, failed_run, "/report")).status == 404


def test_the_page_and_its_parts_are_served(server):
    page = get(server, "/")
    assert page.status == 200
    assert page.headers["Content-Type"] == "text/html; charset=utf-8"
    assert page.headers["Content-Security-Policy"] == (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:"
    )
    assert page.headers["Cache-Control"] == "no-store"
    assert page.headers["X-Content-Type-Options"] == "nosniff"
    for name in ("app.js", "style.css", "plotly.js"):
        assert get(server, f"/static/{name}").status == 200


@pytest.mark.parametrize(
    "path",
    [
        "/api/runs/../../etc/passwd",
        "/static/../server.py",
        "/static/%2e%2e/server.py",
        "/static/index.html/../../server.py",
        "/api/runs/%2e%2e/report",
        "/api/runs/unknown",
        "/api/runs/000000000000",
        "/api/runs/000000000000/report",
        "/favicon.ico",
    ],
)
def test_nothing_outside_the_list_is_served(server, path):
    assert get(server, path).status == 404


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8765", "127.0.0.1", ""])
def test_another_host_name_is_refused(server, host):
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    connection.putrequest("GET", "/api/runs", skip_host=True)
    connection.putheader("Host", host)
    connection.endheaders()
    assert connection.getresponse().status == 403
    connection.close()
    name = f"localhost:{server.server_port}"
    assert get(server, "/api/runs", host=name).status == 200


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "HEAD", "BREW"])
def test_writing_is_refused(server, method):
    assert get(server, "/api/runs", method=method).status == 405


def test_the_page_is_reachable_only_from_this_computer(server):
    assert server.server_address[0] == "127.0.0.1"


def test_a_broken_run_does_not_hide_the_others(server, failed_run):
    (failed_run / "status.json").write_text('{"state": [], "observation": 3}')
    runs = {run["name"]: run for run in get(server, "/api/runs").json()}
    assert runs["oracle"]["lifecycle"] == "completed"
    assert runs["failed"]["lifecycle"] == "unknown"
    assert runs["failed"]["problems"]
    assert get(server, address(server, failed_run)).status == 200


def test_reading_leaves_the_experiment_untouched(server, oracle_run):
    def state():
        return {
            path: (
                path.stat().st_mtime_ns,
                path.read_bytes() if path.is_file() else b"",
            )
            for path in sorted([oracle_run, *oracle_run.rglob("*")])
        }

    before = state()
    run = address(server, oracle_run)
    for rest in ("", "/epochs", "/resources", "/logs?node=edge-1", "/report"):
        get(server, run + rest)
    assert state() == before


SUPERVISED = """
import sys, time
from pathlib import Path
from edgelab.one_shot.supervision import CampaignSupervision
output = Path(sys.argv[1])
output.mkdir()
CampaignSupervision(output, cadence=0.05, presentation=None).run(lambda: time.sleep(2))
"""


def test_killing_the_page_does_not_touch_a_supervised_run(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    run = subprocess.Popen([sys.executable, "-c", SUPERVISED, str(root / "live")])
    code = "import sys; from edgelab.app import main; main()"
    options = ["web", "--root", str(root), "--port", "0"]
    page = subprocess.Popen(
        [sys.executable, "-u", "-c", code, *options], stdout=subprocess.PIPE, text=True
    )
    assert page.stdout is not None
    port = int(page.stdout.readline().rstrip().rstrip("/").rpartition(":")[2])
    deadline = time.monotonic() + 10
    while True:
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", "/api/runs")
        runs = json.loads(connection.getresponse().read())
        connection.close()
        if runs and runs[0]["lifecycle"] == "running":
            break
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert os.getpriority(os.PRIO_PROCESS, page.pid) >= 10
    page.send_signal(signal.SIGKILL)
    page.wait()
    assert run.wait(timeout=20) == 0
    status = json.loads((root / "live/status.json").read_text())
    assert status["state"] == "completed"


def append(path, text):
    with path.open("a") as stream:
        stream.write(text)


def test_damaged_rows_are_skipped_and_counted(server, oracle_run):
    (oracle_run / "report.json").unlink()
    path = address(server, oracle_run)
    before = get(server, path).json()
    assert before["skipped"] == 0
    event = json.dumps({"event": "result", "statusCode": 200})
    append(oracle_run / "generator.jsonl", json.dumps({"msg": event}) + "\n")
    plan = {"functions": {"f": {"outbound": [{"sellerId": "edge-2"}]}}}
    row = {"epoch": 9, "nodes": {"edge-1": {"result": {"plan": plan}}}}
    append(oracle_run / "epochs.jsonl", json.dumps(row) + "\n" + "{broken\n")
    after = get(server, path)
    assert after.status == 200
    assert after.json()["skipped"] == 3
    assert after.json()["requests"] == before["requests"]
    assert after.json()["plan"] == before["plan"]


def test_a_half_written_last_sample_is_a_gap(server, oracle_run):
    path = address(server, oracle_run, "/resources")
    before = get(server, path).json()["nodes"]["edge-1"]["cpu"]
    append(
        oracle_run / "vm-resources/edge-1.jsonl",
        '{"timestampUtc": "2026-10-27T23:00:00+00:00", "cpuUtiliz',
    )
    after = get(server, path)
    assert after.status == 200
    points = after.json()["nodes"]["edge-1"]["cpu"]
    assert points[: len(before)] == before
    assert points[-1][1] is None


def test_logs_that_cannot_be_read_do_not_hide_the_run(server, oracle_run):
    exported = oracle_run / "logging/edge-1/loki-query.json"
    exported.parent.mkdir(parents=True)
    exported.write_text('{"data": {"resu')
    answer = get(server, address(server, oracle_run, "/logs?node=edge-1"))
    assert answer.status == 200
    assert answer.json()["source"] == "unavailable"
    assert "could not be read" in answer.json()["reason"]


def test_an_unexpected_file_gets_an_answer_with_the_reason(server, oracle_run):
    (oracle_run / "manifest.json").write_text('{"nodes": 7}')
    answer = get(server, address(server, oracle_run))
    assert answer.status == 500
    assert b"TypeError" in answer.body
