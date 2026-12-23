#!/usr/bin/env python3
"""Compare the two pilot invocation contracts captured by the curl recorder.

This is scoped evidence, not a workflow parity verdict. Keep raw traces. Only
executionId values are normalized; object key order follows JSON semantics.
HTTP status, complete payload shape, request bytes and content type are checked.
"""

import argparse
import gzip
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

PATHS = (
    "/v1/functions/word-stats-java:invoke",
    "/v1/functions/k8s-sync-queue:invoke",
)


def read_trace(path: Path) -> str:
    """Preserve raw trace whitespace through lossless binary storage."""
    if path.exists():
        return path.read_text()
    return gzip.decompress(Path(str(path) + ".gz").read_bytes()).decode()


def invocation(directory: Path, endpoint: str) -> dict:
    """Require one unambiguous exchange and decode its trace blocks."""
    matches = []
    for path in sorted((directory / "http").glob("*.json")):
        record = json.loads(path.read_text())
        if any(
            arg.startswith("http") and urlsplit(arg).path == endpoint
            for arg in record["argv"]
        ):
            matches.append(record)
    if len(matches) != 1:
        raise ValueError(f"Expected one exchange for {endpoint}, found {len(matches)}")
    record = matches[0]
    blocks: dict[str, list[str]] = {}
    mode = ""
    for line in read_trace(directory / "http" / record["trace"]).splitlines():
        if line.startswith(("=> ", "<= ")):
            mode = line.split(",", 1)[0]
        elif line.startswith("== "):
            mode = ""
        elif re.match(r"^[0-9a-f]{4,}: ", line):
            blocks.setdefault(mode, []).append(line.split(": ", 1)[1])
    headers = blocks["<= Recv header"]
    statuses = [int(h.split()[1]) for h in headers if h.startswith("HTTP/")]
    if len(statuses) != 1:
        raise ValueError("Multiple or missing HTTP responses")
    fields = {
        k.lower(): v.strip() for h in headers if ":" in h for k, v in [h.split(":", 1)]
    }
    if fields.get("transfer-encoding"):
        raise ValueError("Chunked trace requires a lossless decoder")
    payload = json.loads("".join(blocks["<= Recv data"]))
    if "executionId" in payload:
        if payload["executionId"] != fields.get("x-execution-id"):
            raise ValueError("Execution ID header/body mismatch")
        payload["executionId"] = "<execution-id>"
    return {
        "returncode": record["returncode"],
        "status": statuses[0],
        "request": "".join(blocks.get("=> Send data", [])),
        "content_type": fields.get("content-type"),
        "execution_header_present": "x-execution-id" in fields,
        "payload": payload,
    }


def compare(left: Path, right: Path) -> dict:
    """Keep both observed contracts, with an exact normalized comparison."""
    rows = []
    for endpoint in PATHS:
        java, rust = invocation(left, endpoint), invocation(right, endpoint)
        rows.append(
            {
                "endpoint": endpoint,
                "status": "PASS" if java == rust else "FAIL",
                "java": java,
                "rust": rust,
            }
        )
    return {
        "scope": "two synchronous pilot invocations; not complete workflow parity",
        "normalizations": ["top-level executionId", "JSON object key order"],
        "rows": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("java", type=Path)
    parser.add_argument("rust", type=Path)
    args = parser.parse_args()
    result = compare(args.java, args.rust)
    print(json.dumps(result, indent=2, sort_keys=True))
    raise SystemExit(any(row["status"] != "PASS" for row in result["rows"]))
