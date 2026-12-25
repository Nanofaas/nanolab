import json

import pytest

from edgelab.web.traffic import Requests, final_counts, planned


@pytest.fixture
def epoch_row(oracle_run):
    with (oracle_run / "epochs.jsonl").open() as stream:
        return json.loads(stream.readline())


def request(event, number=0, *, epoch=0, origin="edge-1", **more):
    message = {
        "event": event,
        "epoch": epoch,
        "origin": origin,
        "originalId": f"{epoch}:{origin}:{number}",
        "url": f"http://192.0.2.{origin[-1]}:8080/v1/functions/work:invoke",
        **more,
    }
    return {"level": "info", "source": "console", "msg": json.dumps(message)}


OK = {"statusCode": 200, "responseStatus": "success"}


def test_a_neighbour_rate_uses_the_flow_quantum(epoch_row):
    links = planned(epoch_row, 0.05)["links"]
    # Two assignments to the same neighbour: 21 + 5 = 26 quanta.
    assert [
        link
        for link in links
        if (link["source"], link["target"], link["function"])
        == ("edge-2", "edge-3", "one-shot-arithmetic")
    ] == [
        {
            "source": "edge-2",
            "target": "edge-3",
            "function": "one-shot-arithmetic",
            "rate": pytest.approx(1.3),
        }
    ]
    local = [link for link in links if link["source"] == link["target"] == "edge-2"]
    assert {link["function"]: link["rate"] for link in local}[
        "one-shot-arithmetic"
    ] == pytest.approx(0.75)
    assert all(link["rate"] > 0 for link in links)


def test_the_cloud_rate_is_a_link_to_the_cloud(epoch_row):
    functions = epoch_row["nodes"]["edge-1"]["result"]["plan"]["functions"]
    functions["one-shot-sort"]["cloudRate"] = 3.5
    links = planned(epoch_row, 0.05)["links"]
    assert {
        "source": "edge-1",
        "target": "cloud",
        "function": "one-shot-sort",
        "rate": 3.5,
    } in links


def test_a_node_without_a_plan_is_shown_without_links(epoch_row):
    epoch_row["nodes"]["edge-3"] = {
        "executionUsable": False,
        "result": {"status": "DEGRADED", "reason": "no plan", "plan": None},
    }
    shown = planned(epoch_row, 0.05)
    assert shown["nodes"]["edge-3"] == {
        "status": "DEGRADED",
        "usable": False,
        "reason": "no plan",
    }
    assert [link for link in shown["links"] if link["source"] == "edge-3"] == []
    epoch_row["nodes"]["edge-3"] = {}
    assert planned(epoch_row, 0.05)["nodes"]["edge-3"]["status"] is None


def test_warmup_is_counted_apart():
    requests = Requests()
    requests.add([request("emitted", epoch=-1), request("result", epoch=-1, **OK)])
    totals = requests.totals()
    assert totals["warmup"] == {"sent": 1, "answered": 1}
    assert (totals["sent"], totals["answered"], totals["forwarded"]) == (0, 0, {})


def test_a_target_address_becomes_a_node_name():
    requests = Requests()
    requests.add(
        [
            request("emitted", 1),
            request("emitted", 2),
            request("result", 1, offloadedTarget="http://192.0.2.3:8080", **OK),
            request("result", 2, offloadedTarget="http://192.0.2.9:8080", **OK),
            # The name can become known after the answer that needs it.
            request("emitted", 1, origin="edge-3"),
        ]
    )
    assert requests.totals()["forwarded"] == {"edge-3": 1, "unknown": 1}


def test_a_refused_request_is_a_failure_not_a_missing_answer():
    requests = Requests()
    requests.add([request("emitted", number) for number in range(4)])
    requests.add([request("result", 0, statusCode=429, responseStatus=None)])
    requests.add([request("result", 1, statusCode=200, responseStatus="error")])
    requests.add([request("result", 2, **OK)])
    totals = requests.totals()
    assert (totals["succeeded"], totals["failed"], totals["waiting"]) == (1, 2, 1)
    assert (totals["sent"], totals["answered"]) == (4, 3)


def test_rows_of_the_load_generator_itself_are_ignored():
    requests = Requests()
    requests.add([{"msg": "running"}, {"msg": "3"}, {}, {"msg": '{"event":"other"}'}])
    assert requests.totals()["sent"] == 0


def test_recorded_requests_are_read(oracle_run):
    requests = Requests()
    rows = (oracle_run / "generator.jsonl").read_text().splitlines()
    requests.add([json.loads(row) for row in rows])
    totals = requests.totals()
    assert totals["sent"] and totals["warmup"]["sent"]
    assert "unknown" not in totals["forwarded"]


def test_final_counts_come_from_the_report_without_loading_it(oracle_run):
    assert final_counts(oracle_run) == {
        "planned": 92898,
        "emitted": 92898,
        "completed": 84013,
        "errors": 1886,
        "censored": 6999,
    }
    assert final_counts(oracle_run.parent) is None
