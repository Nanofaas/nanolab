import json
from datetime import UTC, datetime, timedelta

import pytest

from edgelab.web.resources import node_series

NOW = datetime(2026, 10, 27, 15, 0, 3, tzinfo=UTC)
END = int(NOW.timestamp()) - 3  # the last 5 s step


def metrics(gap=()):
    """Answer like the operator's Prometheus, one node, two containers."""

    def series(labels, value):
        steps = range(END - 600, END + 1, 5)
        return {
            "metric": {"node": "edge-1", **labels},
            "values": [[at, str(value)] for at in steps if at not in gap],
        }

    function = {
        "name": "nl-edge-1-work-r2",
        "id": "/docker/abc",
        "container_label_io_nanofaas_managed": "true",
        "container_label_io_nanofaas_function": "ns/work",
        "container_label_io_nanofaas_replica": "2",
    }

    def answer(_path, query):
        text = query["query"]
        if "node_cpu" in text:
            found = [
                series({"cpu": "0", "mode": "idle"}, 0.75),
                series({"cpu": "0", "mode": "user"}, 0.25),
            ]
        elif "node_memory_(" in text:
            sizes = {"MemTotal": 4000, "MemAvailable": 1000}
            sizes |= {"SwapTotal": 0, "SwapFree": 0}
            found = [
                series({"__name__": f"node_memory_{name}_bytes"}, size)
                for name, size in sizes.items()
            ]
        elif "throttled_seconds" in text:
            found = [series(function, 0.1)]
        elif "container_cpu_usage" in text:
            found = [series(function, 0.5)]
        elif "container_memory" in text:
            found = [series(function, 64), series({"name": "cp", "id": "/x"}, 300)]
        else:
            raise AssertionError(text)
        return {"status": "success", "data": {"resultType": "matrix", "result": found}}

    return answer


@pytest.fixture
def prometheus(service):
    service.answer = metrics()
    return service


def endpoints(url):
    return {"prometheus": url, "loki": None}


def test_a_live_run_shows_its_nodes_and_containers(prometheus, oracle_run):
    shown = node_series(oracle_run, endpoints(prometheus.url), live=True, now=NOW)
    assert (shown["source"], shown["reason"]) == ("prometheus", None)
    node = shown["nodes"]["edge-1"]
    assert len(node["cpu"]) == 121
    assert node["cpu"][-1] == [END, 0.25]
    assert node["memory"][-1] == [END, 3000]
    work = node["containers"]["work r2"]
    assert work["cpu"][-1] == [END, 0.5]
    assert work["memory"][-1] == [END, 64]
    assert work["throttled"][-1] == [END, 0.1]
    assert node["containers"]["cp"]["memory"][-1] == [END, 300]
    assert node["containers"]["cp"]["cpu"][-1] == [END, None]


def test_prometheus_is_asked_once_in_five_seconds(prometheus, oracle_run):
    for seconds, groups in ((0, 1), (4, 1), (6, 2)):
        node_series(
            oracle_run,
            endpoints(prometheus.url),
            live=True,
            now=NOW + timedelta(seconds=seconds),
        )
        assert len(prometheus.requests) == groups * 5


def test_a_missed_scrape_stays_a_gap(service, oracle_run):
    service.answer = metrics(gap=(END - 50,))
    shown = node_series(oracle_run, endpoints(service.url), live=True, now=NOW)
    node = shown["nodes"]["edge-1"]
    assert [END - 50, None] in node["cpu"]
    assert [END - 50, None] in node["memory"]
    assert [END - 50, None] in node["containers"]["work r2"]["memory"]


def test_a_finished_run_never_asks_prometheus(prometheus, oracle_run):
    shown = node_series(oracle_run, endpoints(prometheus.url), live=False, now=NOW)
    assert shown["source"] == "file"
    assert prometheus.requests == []
    assert set(shown["nodes"]) == {"edge-1", "cloud"}
    node = shown["nodes"]["edge-1"]
    assert node["cpu"][0] == [pytest.approx(1793110396.601376), 0.05]
    assert node["memory"][0][1] == 1004240896
    assert "one-shot-arithmetic r1" in node["containers"]


def test_a_missing_row_in_the_file_is_a_gap(oracle_run):
    path = oracle_run / "vm-resources/edge-1.jsonl"
    rows = path.read_text().splitlines()
    path.write_text("\n".join([*rows[:2], *rows[5:]]) + "\n")
    shown = node_series(oracle_run, {}, live=False, now=NOW)
    values = [value for _at, value in shown["nodes"]["edge-1"]["cpu"]]
    assert values.count(None) == 1
    assert values[2] is None


def test_a_long_file_is_thinned_but_keeps_its_gaps(oracle_run):
    path = oracle_run / "vm-resources/edge-1.jsonl"
    start = datetime(2026, 10, 27, 14, tzinfo=UTC)
    with path.open("w") as stream:
        for second in range(5000):
            if second == 2503:
                continue
            row = {
                "timestampUtc": (start + timedelta(seconds=second)).isoformat(),
                "cpuUtilization": 0.5,
                "memoryUsedBytes": 1,
                "containers": [],
            }
            stream.write(json.dumps(row, separators=(",", ":")) + "\n")
    cpu = node_series(oracle_run, {}, live=False, now=NOW)["nodes"]["edge-1"]["cpu"]
    assert 500 < len(cpu) <= 1000
    assert [value for _at, value in cpu].count(None) == 1


def test_a_silent_prometheus_says_unavailable(oracle_run):
    shown = node_series(oracle_run, endpoints("http://127.0.0.1:1"), live=True, now=NOW)
    assert (shown["source"], shown["nodes"]) == ("unavailable", {})
    assert shown["reason"]


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.5:9090",
        "http://127.0.0.1.example:9090",
        "http://127.0.0.1:9090@10.0.0.5:80",
        "file:///etc/passwd",
        None,
    ],
)
def test_only_loopback_endpoints_are_contacted(oracle_run, monkeypatch, url):
    monkeypatch.setattr(
        "edgelab.web.services.HTTPConnection",
        lambda *_a, **_k: pytest.fail("no connection may be opened"),
    )
    shown = node_series(oracle_run, endpoints(url), live=True, now=NOW)
    assert shown["source"] == "unavailable"
    assert shown["reason"]


def test_a_run_without_recorded_resources_says_so(failed_run):
    shown = node_series(failed_run, {}, live=False, now=NOW)
    assert (shown["source"], shown["nodes"]) == ("unavailable", {})
