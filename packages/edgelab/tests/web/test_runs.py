import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from edgelab.web.runs import find_runs, summarize

NOW = datetime(2026, 10, 27, 16, tzinfo=UTC)


def write_status(directory, *, state, at=NOW, **more):
    (directory / "status.json").write_text(
        json.dumps({"state": state, "atUtc": at.isoformat(), **more})
    )


@pytest.mark.parametrize(
    ("state", "age", "expected"),
    [
        ("starting", 1, "running"),
        ("running", 14, "running"),
        ("running", 16, "no-signal"),
        ("cleanup", 14, "cleanup"),
        ("cleanup", 16, "no-signal"),
        ("archiving", 600, "archiving"),
        ("completed", 10**6, "completed"),
        ("failed", 10**6, "failed"),
        ("something-new", 1, "unknown"),
    ],
)
def test_silence_is_never_shown_as_running(state, age, expected, tmp_path):
    write_status(tmp_path, state=state, at=NOW - timedelta(seconds=age))
    assert summarize(tmp_path, NOW)["lifecycle"] == expected


def test_a_completed_run_with_invalid_evidence_says_both(oracle_run):
    summary = summarize(oracle_run, NOW)
    assert (summary["lifecycle"], summary["validity"]) == ("completed", "invalid")
    assert summary["violations"] == [
        "missing physical receipt/completion or unresolved outcome",
        "whole-VM resource telemetry coverage incomplete",
    ]
    assert summary["qualified"] is False
    assert summary["problems"] == []


def test_a_summary_names_the_run_and_its_times(oracle_run):
    summary = summarize(oracle_run, NOW)
    assert (summary["name"], summary["workflow"]) == ("oracle", "one-shot-observation")
    assert (summary["mode"], summary["epochCount"]) == ("oracle", 54)
    assert summary["startedAt"] == "2026-10-27T13:22:18.835419+00:00"
    # 54 intervals of 60 s after the anchor.
    assert summary["endsAt"] == "2026-10-27T15:20:01.686879+00:00"
    assert summary["lastSignalAt"] == "2026-10-27T15:42:58.291610+00:00"


def test_a_run_that_failed_at_the_start_keeps_its_cause(failed_run):
    summary = summarize(failed_run, NOW)
    assert (summary["lifecycle"], summary["validity"]) == ("failed", "not-evaluated")
    assert "multipass" in summary["cause"]
    assert (summary["mode"], summary["epoch"], summary["endsAt"]) == (None, None, None)


def test_a_corrupt_status_is_a_problem_not_a_crash(tmp_path):
    for text in ("{", "[]", '{"state": "running", "atUtc": "yesterday"}'):
        (tmp_path / "status.json").write_text(text)
        summary = summarize(tmp_path, NOW)
        assert summary["lifecycle"] in {"unknown", "no-signal"}
        assert summary["problems"]


def test_the_latest_repetition_gives_the_mode_and_all_give_the_validity(tmp_path):
    write_status(tmp_path, state="completed")
    (tmp_path / "workflow.jsonl").write_text('{"workflow_id":"one-shot-experiment"}\n')
    for number, (mode, valid) in enumerate((("oracle", False), ("ewma", True))):
        directory = tmp_path / f"rep-0-{mode}"
        directory.mkdir()
        path = directory / "manifest.json"
        path.write_text(json.dumps({"mode": mode, "purpose": "scientific-experiment"}))
        os.utime(path, (number + 1, number + 1))
        (directory / "evidence.json").write_text(
            '{"observations":{},"planned":1,"received":1,"valid":'
            + ("true" if valid else "false")
            + ',"violations":'
            + ("[]" if valid else '["lost, \\"b\\""]')
            + "}"
        )
    summary = summarize(tmp_path, NOW)
    assert (summary["workflow"], summary["mode"]) == ("one-shot-experiment", "ewma")
    assert (summary["validity"], summary["qualified"]) == ("invalid", True)
    assert summary["violations"] == ['rep-0-oracle: lost, "b"']


def test_a_repetition_without_evidence_leaves_the_validity_open(tmp_path):
    write_status(tmp_path, state="failed")
    for mode in ("oracle", "ewma"):
        (tmp_path / f"rep-0-{mode}").mkdir()
        (tmp_path / f"rep-0-{mode}/manifest.json").write_text("{}")
    (tmp_path / "rep-0-oracle/evidence.json").write_text(
        '{"valid":true,"violations":[]}'
    )
    assert summarize(tmp_path, NOW)["validity"] == "not-evaluated"


def test_huge_evidence_is_not_loaded(tmp_path):
    write_status(tmp_path, state="completed")
    with (tmp_path / "evidence.json").open("wb") as stream:
        stream.write(b'{"cells":[')
        stream.seek(3 * 1024**3)  # sparse: takes no space, fails if read whole
        stream.write(b'],"received":1,"valid":true,"violations":[]}\n')
    assert summarize(tmp_path, NOW)["validity"] == "valid"


def test_runs_are_found_up_to_three_levels_and_never_inside_a_run(tmp_path):
    for name in ("a", "group/b", "one/two/c", "one/two/three/d", "a/rep-0-oracle"):
        (tmp_path / name).mkdir(parents=True)
        (tmp_path / name / "manifest.json").write_text("{}")
    (tmp_path / "empty").mkdir()
    found = find_runs(tmp_path)
    assert [str(run.path.relative_to(tmp_path.resolve())) for run in found] == [
        "a",
        "group/b",
        "one/two/c",
    ]
    assert all(len(run.id) == 12 for run in found)
    assert len({run.id for run in found}) == 3
    assert found == find_runs(tmp_path)


def test_a_link_outside_the_root_is_not_a_run(tmp_path):
    outside, root = tmp_path / "outside", tmp_path / "root"
    outside.mkdir()
    root.mkdir()
    write_status(outside, state="completed")
    (root / "link").symlink_to(outside)
    assert find_runs(root) == []


def test_a_missing_root_has_no_runs(tmp_path):
    assert find_runs(tmp_path / "none") == []


def test_a_summary_says_which_repetition_it_shows(tmp_path, oracle_run):
    for index, mode in enumerate(("baseline", "oracle")):
        directory = tmp_path / f"campaign/rep-0-{mode}"
        directory.mkdir(parents=True)
        (directory / "manifest.json").write_text(json.dumps({"mode": mode}))
        os.utime(directory / "manifest.json", (index, index))
    found = summarize(tmp_path / "campaign", NOW)
    assert (found["mode"], found["repetition"], found["repetitions"]) == (
        "oracle",
        "rep-0-oracle",
        2,
    )
    alone = summarize(oracle_run, NOW)
    assert (alone["repetition"], alone["repetitions"]) == (None, 0)
