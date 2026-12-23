"""Differential evidence must reject changed payloads, status and missing traces."""

import json
import runpy
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE = ROOT / "docs/testing/evolution-20261223/evidence"
TOOL = runpy.run_path(str(ROOT / "scripts/evolution-http-contracts.py"))


def test_kubernetes_invocation_contracts_match_with_raw_evidence():
    report = TOOL["compare"](
        EVIDENCE / "k8s-java-candidate", EVIDENCE / "k8s-rust-candidate"
    )
    assert len(report["rows"]) == 2
    assert all(row["status"] == "PASS" for row in report["rows"])


@pytest.mark.parametrize("mutation", ["payload", "status", "missing", "duplicate"])
def test_negative_invocation_contract_mutation(tmp_path, mutation):
    shutil.copytree(EVIDENCE / "k8s-rust-candidate/http", tmp_path / "http")
    for path in (tmp_path / "http").glob("*.json"):
        record = json.loads(path.read_text())
        if any("word-stats-java:invoke" in arg for arg in record["argv"]):
            break
    else:
        pytest.fail("Missing captured invocation fixture")
    trace = tmp_path / "http" / record["trace"]
    if mutation == "missing":
        path.unlink()
    elif mutation == "duplicate":
        shutil.copyfile(path, path.with_name("duplicate.json"))
    else:
        original = TOOL["read_trace"](trace)
        changed = original.replace(
            '"wordCount":100' if mutation == "payload" else "HTTP/1.1 200 OK",
            '"wordCount":999' if mutation == "payload" else "HTTP/1.1 500 Error",
        )
        assert changed != original
        trace.write_text(changed)
    if mutation in {"missing", "duplicate"}:
        with pytest.raises(ValueError, match="Expected one exchange"):
            TOOL["compare"](EVIDENCE / "k8s-java-candidate", tmp_path)
    else:
        report = TOOL["compare"](EVIDENCE / "k8s-java-candidate", tmp_path)
        assert report["rows"][0]["status"] == "FAIL"
