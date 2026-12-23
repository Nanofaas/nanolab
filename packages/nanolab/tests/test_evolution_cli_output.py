"""Bounded offline CLI comparison preserves differences and original bytes."""

import gzip
import importlib.util
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "evolution_cli_output", ROOT / "scripts/evolution-cli-output.py"
)
assert SPEC is not None and SPEC.loader is not None
TOOL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TOOL)


def bundle(tmp_path, name, records):
    """Create raw command fixtures with deliberately unordered filenames."""
    source = tmp_path / name / "cli"
    source.mkdir(parents=True)
    identity = source.parent / "identity.json"
    identity.write_text('{"status":"PASS"}\n')
    for index, record in enumerate(records):
        # Filenames deliberately reverse chronological order.
        stem = f"{100 - index:032x}"
        path = source / f"{stem}.json"
        argv = [
            "-classpath",
            f"{source.parent}/runs/cli-distribution-{'a' * 32}/cli/lib/client.jar",
            TOOL.MAIN_CLASS,
            "--endpoint",
            "http://127.0.0.1:18080",
            *record.get("operation", ["fn", "list"]),
        ]
        path.write_text(json.dumps({"argv": argv, "returncode": record.get("rc", 0)}))
        os.utime(path, ns=(1000 + index, 1000 + index))
        for stream in ("stdout", "stderr"):
            (source / f"{stem}.{stream}.log").write_bytes(record.get(stream, b""))
    return source, tmp_path / f"capture-{name}", identity


def compare_records(tmp_path, left, right):
    """Capture and compare twice to verify deterministic reports."""
    captures = []
    for name, records in (("left", left), ("right", right)):
        source, target, identity = bundle(tmp_path, name, records)
        TOOL.capture(source, target, identity, expected=len(records))
        captures.append(target)
    result = TOOL.compare(*captures)
    assert TOOL.encode(result) == TOOL.encode(TOOL.compare(*captures))
    return result


def test_receipt_precedes_copy_and_preserves_bytes_and_order(tmp_path, monkeypatch):
    """Freeze source chronology before copying and retain exact original bytes."""
    records = [{"stdout": b"first\r\n \t"}, {"stderr": b"second"}]
    source, target, identity = bundle(tmp_path, "raw", records)
    write = TOOL.write_once
    writes = []

    def observed(path, payload):
        writes.append(path.name)
        if path.suffix == ".gz":
            assert (target / "order-receipt.json").exists()
        write(path, payload)

    monkeypatch.setattr(TOOL, "write_once", observed)
    manifest = TOOL.capture(source, target, identity, expected=2)
    assert writes[0] == "order-receipt.json"
    _, loaded = TOOL.load_capture(target)
    assert loaded[0]["stdout"] == records[0]["stdout"]
    assert loaded[1]["stderr"] == records[1]["stderr"]
    assert loaded[0]["record"] > loaded[1]["record"]
    for item in manifest["files"]:
        assert (
            gzip.decompress((target / item["stored"]).read_bytes())
            == (source / item["name"]).read_bytes()
        )
    assert TOOL.capture(source, target, identity, expected=2) == manifest


def test_allowed_ids_timestamps_and_json_key_order(tmp_path):
    """Normalize only explicitly authorized fields and semantic JSON ordering."""
    left = [
        {
            "operation": ["invoke", "f", "--data", '{"b":2,"a":1}'],
            "stdout": (
                b'{"executionId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",'
                b'"output":{"x":1}}'
            ),
        },
        {
            "operation": ["control-plane", "config", "patch"],
            "stdout": b'{"appliedAt":"2026-12-23T00:00:00Z","changeId":"same"}',
        },
    ]
    right = [
        {
            "operation": ["invoke", "f", "--data", '{"a":1,"b":2}'],
            "stdout": (
                b'{"output":{"x":1},'
                b'"executionId":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"}'
            ),
        },
        {
            "operation": ["control-plane", "config", "patch"],
            "stdout": b'{"changeId":"same","appliedAt":"2026-12-23T01:00:00.123Z"}',
        },
    ]
    assert compare_records(tmp_path, left, right)["status"] == "PASS"


@pytest.mark.parametrize(
    "changed",
    [
        {"stdout": b'{"output":{"x":2}}'},
        {"stdout": b'{"output":{"x":true}}'},
        {"stdout": b'{"output":{}}'},
        {"stdout": b'{"output":{"x":null}}'},
        {"stdout": b'{"output":{"x":1}}', "rc": 1},
        {"stdout": b'{"output":{"x":1}}', "stderr": b"error"},
        {"stdout": b'{"output":{"x":1,"x":1}}'},
    ],
)
def test_negative_payload_status_missing_type_error_duplicate(tmp_path, changed):
    """Reject changed output, exit status, missing values and duplicate keys."""
    original = {"stdout": b'{"output":{"x":1}}'}
    assert compare_records(tmp_path, [original], [changed])["status"] == "FAIL"


def test_nested_ids_change_ids_and_temp_paths_are_not_normalized(tmp_path):
    """Preserve identifiers and paths outside the explicit normalization scope."""
    left = [
        {"operation": ["invoke", "f"], "stdout": b'{"output":{"executionId":"a"}}'},
        {
            "operation": ["control-plane", "config", "patch"],
            "stdout": b'{"changeId":"a"}',
        },
        {"operation": ["fn", "apply", "--file", "/tmp/tmp.a"]},
    ]
    right = [
        {"operation": ["invoke", "f"], "stdout": b'{"output":{"executionId":"b"}}'},
        {
            "operation": ["control-plane", "config", "patch"],
            "stdout": b'{"changeId":"b"}',
        },
        {"operation": ["fn", "apply", "--file", "/tmp/tmp.b"]},
    ]
    report = compare_records(tmp_path, left, right)
    assert report["counts"] == {"FAIL": 3}
    assert report["rows"][2]["input_file_evidence"].startswith("BLOCKED")
    assert report["rows"][2]["output_status"] == "PASS"


def test_equal_file_paths_do_not_prove_input_bytes(tmp_path):
    """Keep missing file contents blocked even when their paths match."""
    row = {"operation": ["fn", "apply", "--file", "/tmp/same"]}
    assert compare_records(tmp_path, [row], [row])["status"] == "BLOCKED"


@pytest.mark.parametrize("mutate", [False, True])
def test_typed_openapi_format_difference_and_schema_mutation(tmp_path, mutate):
    """Record format changes while comparing actual typed contract content."""
    operation = ["control-plane", "contract"]
    left = {
        "operation": operation,
        "stdout": b"openapi: 3.0.1\npaths: {}\ninfo:\n  title: on\n",
    }
    right = {
        "operation": operation,
        "stdout": json.dumps(
            {
                "openapi": "3.0.1",
                "paths": {"/new": {}} if mutate else {},
                "info": {"title": "on"},
            }
        ).encode(),
    }
    report = compare_records(tmp_path, [left], [right])
    assert report["status"] == ("FAIL" if mutate else "PASS")
    assert report["rows"][0]["formats"]["stdout"]["different"]


def test_missing_extra_occurrences_fail(tmp_path):
    """Reject an unmatched command occurrence."""
    report = compare_records(tmp_path, [{}, {}], [{}])
    assert report["status"] == "FAIL"
    assert (
        report["rows"][1]["differences"][0]["difference"]
        == "missing/extra command occurrence"
    )


def test_tied_chronology_rejected_before_copy(tmp_path):
    """Reject ambiguous order before creating a capture."""
    source, target, identity = bundle(tmp_path, "ties", [{}, {}])
    for path in source.glob("*.json"):
        os.utime(path, ns=(100, 100))
    with pytest.raises(ValueError, match="Ambiguous command chronology"):
        TOOL.capture(source, target, identity, expected=2)
    assert not target.exists()


def test_unknown_source_file_rejected(tmp_path):
    """Refuse to silently omit an orphan source file."""
    source, target, identity = bundle(tmp_path, "orphan", [{}])
    (source / "orphan.log").write_bytes(b"not inventoried")
    with pytest.raises(ValueError, match="orphan"):
        TOOL.capture(source, target, identity, expected=1)


def test_tampered_capture_rejected(tmp_path):
    """Reject changed compressed evidence against its raw and stored hashes."""
    source, target, identity = bundle(tmp_path, "tamper", [{}])
    manifest = TOOL.capture(source, target, identity, expected=1)
    (target / manifest["files"][0]["stored"]).write_bytes(gzip.compress(b"{}", mtime=0))
    with pytest.raises(ValueError, match="integrity mismatch"):
        TOOL.load_capture(target)


def test_text_eof_whitespace_remains_significant(tmp_path):
    """Preserve EOF differences in plain text output."""
    assert (
        compare_records(tmp_path, [{"stdout": b"ok\n"}], [{"stdout": b"ok"}])["status"]
        == "FAIL"
    )


@pytest.mark.parametrize(
    ("label", "left", "right"),
    [
        ("baseline-final-java", "baseline-java", "final-java"),
        ("baseline-final-rust", "baseline-rust", "final-rust"),
        ("baseline-java-rust", "baseline-java", "baseline-rust"),
        ("final-java-rust", "final-java", "final-rust"),
    ],
)
def test_recorded_reports_reproduce_from_verified_raw_bytes(label, left, right):
    """Recompute committed evidence without reading temporary or product sources."""
    directory = Path("docs/testing/evolution-20261223")
    # Report paths are repository-relative to remain independent of checkout root.
    previous = Path.cwd()
    try:
        os.chdir(ROOT)
        report = TOOL.compare(
            directory / f"evidence/cli-{left}", directory / f"evidence/cli-{right}"
        )
        assert (
            TOOL.encode(report) == (directory / f"cli-output-{label}.json").read_bytes()
        )
        assert len(report["rows"]) == 18
        assert report["status"] == "FAIL"
    finally:
        os.chdir(previous)
