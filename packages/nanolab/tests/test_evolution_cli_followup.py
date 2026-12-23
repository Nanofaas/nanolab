"""Pre-launch CLI input receipts must survive deletion by the launched client."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RECORDER = ROOT / "scripts/evolution-record-java-cli.py"


def test_file_bytes_and_receipt_exist_before_client_launch(tmp_path):
    """Use a real child that verifies the receipt then deletes its input."""
    payload = b'{"rateMaxPerSecond":999999}\r\n '
    source = tmp_path / "request.json"
    source.write_bytes(payload)
    output = tmp_path / "records"
    child = tmp_path / "java"
    child.write_text(
        f"#!{sys.executable}\n"
        "import json,os,sys\nfrom pathlib import Path\n"
        "p=Path(sys.argv[-1]); d=Path(os.environ['NANOLAB_CLI_EVIDENCE'])\n"
        "receipts=list(d.glob('*.inputs.json')) if d.exists() else []\n"
        "print('receipt-before-launch' if receipts else 'MISSING')\n"
        "p.unlink()\n"
    )
    child.chmod(0o755)
    recorder = RECORDER
    result = subprocess.run(
        [
            sys.executable,
            str(recorder),
            "-classpath",
            "/owned/cli/lib/a.jar",
            "--file",
            str(source),
        ],
        env=os.environ
        | {
            "NANOLAB_REAL_JAVA": str(child),
            "NANOLAB_CLI_CAPTURE_INPUTS": "1",
            "NANOLAB_CLI_EVIDENCE": str(output),
        },
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == b"receipt-before-launch\n"
    receipt = json.loads(next(output.glob("*.inputs.json")).read_bytes())
    item = receipt["inputs"][0]
    assert item["sha256"] == hashlib.sha256(payload).hexdigest()
    assert (output / item["stored"]).read_bytes() == payload
    assert not source.exists()


def followup_tool():
    """Load only the offline evidence tool, never the product."""
    import runpy

    return runpy.run_path(str(ROOT / "scripts/evolution-cli-followup.py"))


def captured_fixture(
    tmp_path, name, payload=b'{"x":1}\n', output=b"{}", operation=None, omit_input=False
):
    """Construct full chronological captures with verifiable input bindings."""
    import hashlib

    tool = followup_tool()
    source = tmp_path / name / "cli"
    source.mkdir(parents=True)
    identity = source.parent / "identity.json"
    identity.write_text('{"status":"PASS"}\n')
    digest = hashlib.sha256(payload).hexdigest()
    (source / (digest + ".input")).write_bytes(payload)
    for index in range(18):
        stem = f"{index:032x}"
        path = tmp_path / (name + "-input.json")
        argv = [
            tool["LEGACY"]["MAIN_CLASS"],
            *(operation or ["fn", "apply", "--file", str(path)]),
        ]
        inputs = (
            []
            if operation or omit_input
            else [
                {
                    "argv_index": 4,
                    "path": str(path),
                    "stored": digest + ".input",
                    "sha256": digest,
                    "bytes": len(payload),
                }
            ]
        )
        receipt = tool["encode"](
            {"argv": argv, "inputs": inputs, "capture_phase": "before subprocess.run"}
        )
        (source / (stem + ".inputs.json")).write_bytes(receipt)
        metadata = {
            "argv": argv,
            "returncode": 0,
            "input_receipt": stem + ".inputs.json",
            "input_receipt_sha256": tool["sha"](receipt),
        }
        record = source / (stem + ".json")
        record.write_bytes(tool["encode"](metadata))
        os.utime(record, ns=(1000 + index, 1000 + index))
        (source / (stem + ".stdout.log")).write_bytes(output)
        (source / (stem + ".stderr.log")).write_bytes(b"")
    target = tmp_path / (name + "-captured")
    tool["capture"](source, target, identity)
    return target


def test_exact_file_bytes_close_path_gap_without_hiding_argv(tmp_path):
    """Different filenames are matched only by captured exact input hashes."""
    tool = followup_tool()
    left = captured_fixture(tmp_path, "left")
    right = captured_fixture(tmp_path, "right")
    result = tool["compare"](left, right)
    assert result["status"] == "PASS"
    assert all(r["legacy_strict_argv_status"] == "FAIL" for r in result["rows"])
    assert all(r["input_equivalence"] == "PASS" for r in result["rows"])
    assert tool["encode"](result) == tool["encode"](tool["compare"](left, right))


def test_changed_input_bytes_fail_even_with_identical_outputs(tmp_path):
    """An actual request mutation cannot be excused as a temporary path change."""
    tool = followup_tool()
    left = captured_fixture(tmp_path, "left")
    right = captured_fixture(tmp_path, "right", payload=b'{"x":2}\n')
    report = tool["compare"](left, right)
    assert report["status"] == "FAIL"
    assert all(r["input_equivalence"] == "FAIL" for r in report["rows"])


def test_missing_binding_rejected_even_with_recomputed_receipt_hash(tmp_path):
    """Every --file occurrence requires its own bound pre-launch evidence."""
    import pytest

    with pytest.raises(ValueError, match="Missing or duplicate"):
        captured_fixture(tmp_path, "missing", omit_input=True)


def test_tampered_stored_bytes_rejected(tmp_path):
    """Compressed artifacts are validated against original-byte hashes."""
    import gzip

    import pytest

    tool = followup_tool()
    target = captured_fixture(tmp_path, "tampered")
    next(target.glob("*.input.gz")).write_bytes(gzip.compress(b"changed", mtime=0))
    with pytest.raises(ValueError, match="hash mismatch"):
        tool["load_capture"](target)


def test_generated_ids_classified_but_not_suppressed(tmp_path):
    """A UUID-shaped changeId remains a strict difference, not a normative diagnosis."""
    tool = followup_tool()
    operation = ["control-plane", "config", "patch"]
    left = captured_fixture(
        tmp_path,
        "left",
        operation=operation,
        output=b'{"changeId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"}',
    )
    right = captured_fixture(
        tmp_path,
        "right",
        operation=operation,
        output=b'{"changeId":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"}',
    )
    report = tool["compare"](left, right)
    assert report["status"] == "FAIL"
    assert report["rows"][0]["output_differences"][0]["classification"].startswith(
        "run-varying-UUID-field"
    )


def test_openapi_full_exact_values_and_missing_null_are_retained(tmp_path):
    """Classification never truncates annotations or erases structural differences."""
    tool = followup_tool()
    operation = ["control-plane", "contract"]
    long_description = "a" * 600
    left = captured_fixture(
        tmp_path,
        "left",
        operation=operation,
        output=json.dumps(
            {"openapi": "3.0.1", "description": long_description, "paths": {}}
        ).encode(),
    )
    right = captured_fixture(
        tmp_path,
        "right",
        operation=operation,
        output=json.dumps(
            {"openapi": "3.0.1", "description": "different", "paths": {}, "extra": None}
        ).encode(),
    )
    report = tool["compare"](left, right)
    assert report["status"] == "FAIL"
    diffs = {d["path"]: d for d in report["rows"][0]["output_differences"]}
    assert diffs["/stdout/value/description"]["left_exact"]["value"] == long_description
    assert diffs["/stdout/value/extra"]["left_exact"] == {"present": False}
    assert diffs["/stdout/value/extra"]["right_exact"] == {
        "present": True,
        "value": None,
    }


def test_legacy_recorder_default_keeps_schema_exit_and_streams(tmp_path):
    """Opt-in evidence must not change the historical default recording interface."""
    child = tmp_path / "java"
    child.write_text(
        f"#!{sys.executable}\nimport sys\nprint('out')\n"
        "print('err',file=sys.stderr)\nsys.exit(7)\n"
    )
    child.chmod(0o755)
    directory = tmp_path / "records"
    env = os.environ | {
        "NANOLAB_REAL_JAVA": str(child),
        "NANOLAB_CLI_EVIDENCE": str(directory),
    }
    env.pop("NANOLAB_CLI_CAPTURE_INPUTS", None)
    result = subprocess.run(
        [sys.executable, str(RECORDER), "-classpath", "/owned/cli/lib/a.jar"],
        env=env,
        capture_output=True,
        check=False,
    )
    assert (result.returncode, result.stdout, result.stderr) == (7, b"out\n", b"err\n")
    records = list(directory.glob("*.json"))
    assert len(records) == 1
    assert set(json.loads(records[0].read_bytes())) == {"argv", "returncode"}
    assert not list(directory.glob("*.input"))


def test_unreviewed_or_duplicate_fixture_fields_never_retained(tmp_path):
    """Reject secret-like fields and duplicate-key concealment before persistence."""
    import runpy

    import pytest

    capture = runpy.run_path(str(ROOT / "scripts/evolution-cli-inputs.py"))[
        "capture_inputs"
    ]
    output = tmp_path / "records"
    output.mkdir()
    for payload in (
        b'{"token":"private"}',
        b'{"rateMaxPerSecond":"private","rateMaxPerSecond":999999}',
        b'{"env":{"PASSWORD":"private"}}',
    ):
        source = tmp_path / "input.json"
        source.write_bytes(payload)
        with pytest.raises(ValueError, match=r"Duplicate|Refusing"):
            capture(["--file", str(source)], output, "record")
        assert not list(output.iterdir())


def test_exact_yaml_update_fixture_is_accepted_before_launch(tmp_path):
    """The real fn-update fixture is YAML; retain its exact secret-free bytes."""
    import runpy

    helper = runpy.run_path(str(ROOT / "scripts/evolution-cli-inputs.py"))
    payload = b"concurrency: 3\nmaxRetries: 1\ntimeoutMs: 9000\n"
    source = tmp_path / "patch.yaml"
    source.write_bytes(payload)
    output = tmp_path / "records"
    output.mkdir()
    receipt = helper["capture_inputs"](["--file", str(source)], output, "update")
    item = json.loads(receipt.read_bytes())["inputs"][0]
    assert (output / item["stored"]).read_bytes() == payload
