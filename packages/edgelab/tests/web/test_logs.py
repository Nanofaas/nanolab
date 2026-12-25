import json

import pytest

from edgelab.web.logs import log_lines


def stream(rows, **labels):
    return {
        "stream": {"node": "edge-1", **labels},
        "values": [[str(at), json.dumps(line)] for at, line in rows],
    }


def loki(*streams):
    return {"status": "success", "data": {"resultType": "streams", "result": streams}}


def test_live_lines_come_from_loki_in_order(service, oracle_run):
    service.answer = lambda _path, _query: loki(
        stream([(3 * 10**9, {"message": "c", "level": "WARN", "service": "cp"})]),
        stream([(2 * 10**9, {"log": "b\n"}), (10**9, {"log": "a\n"})]),
    )
    shown = log_lines(oracle_run, {"loki": service.url}, live=True, node="edge-1")
    assert (shown["source"], shown["reason"]) == ("loki", None)
    assert [row["text"] for row in shown["lines"]] == ["a", "b", "c"]
    assert shown["lines"][2] == {
        "at": "1970-01-01T00:00:03+00:00",
        "level": "WARN",
        "origin": "cp",
        "text": "c",
    }
    [(path, query)] = service.requests
    assert path == "/loki/api/v1/query_range"
    assert query["query"] == '{job="nanofaas",node="edge-1"} | json | runId="oracle"'
    assert (query["limit"], query["direction"]) == ("200", "backward")


def test_a_node_name_cannot_extend_the_log_query(service, oracle_run):
    with pytest.raises(ValueError, match="unknown node"):
        log_lines(
            oracle_run,
            {"loki": service.url},
            live=True,
            node='edge-1"} or {job="x',
        )
    with pytest.raises(ValueError, match="unknown node"):
        log_lines(oracle_run, {}, live=False, node="../oracle/edge-1")
    assert service.requests == []


def test_a_finished_run_reads_its_exported_lines(service, oracle_run):
    directory = oracle_run / "logging/edge-1"
    directory.mkdir(parents=True)
    exported = loki(stream([(n * 10**9, {"log": f"line {n}"}) for n in range(1500)]))
    (directory / "loki-query.json").write_text(json.dumps(exported))
    shown = log_lines(
        oracle_run, {"loki": service.url}, live=False, node="edge-1", limit=5000
    )
    assert shown["source"] == "file"
    assert len(shown["lines"]) == 1000
    assert shown["lines"][-1]["text"] == "line 1499"
    assert service.requests == []


def test_without_an_export_the_control_plane_log_is_shown(oracle_run):
    shown = log_lines(oracle_run, {}, live=False, node="edge-1", limit=2)
    assert shown["source"] == "file"
    assert len(shown["lines"]) == 2
    assert shown["lines"][0]["level"] == "WARN"
    assert shown["lines"][0]["at"].startswith("2026-10-27T13:27:34")


def test_missing_logs_say_why(oracle_run):
    for live, endpoints in (
        (False, {}),
        (True, {"loki": None}),
        (True, {"loki": "http://10.0.0.5:3100"}),
        (True, {"loki": "http://127.0.0.1:1"}),
    ):
        shown = log_lines(oracle_run, endpoints, live=live, node="cloud")
        assert (shown["source"], shown["lines"]) == ("unavailable", [])
        assert shown["reason"]
