#!/usr/bin/env python3
"""Lossless pre-launch-input CLI evidence; historical normalization stays unchanged."""

import argparse
import gzip
import json
import re
import runpy
from collections import Counter
from pathlib import Path

LEGACY = runpy.run_path(str(Path(__file__).with_name("evolution-cli-output.py")))
encode = LEGACY["encode"]
sha = LEGACY["sha"]
parse = LEGACY["parse_json"]
write_once = LEGACY["write_once"]


def capture(source: Path, target: Path, identity: Path) -> None:
    """Freeze original chronology and every byte hash before copying any file."""
    records = sorted(
        (
            p
            for p in source.glob("*.json")
            if re.fullmatch(r"[0-9a-f]{32}\.json", p.name)
        ),
        key=lambda p: p.stat().st_mtime_ns,
    )
    if len(records) != 18:
        raise ValueError(f"Expected 18 completed command records, found {len(records)}")
    times = [p.stat().st_mtime_ns for p in records]
    if len(set(times)) != len(times):
        raise ValueError("Ambiguous command chronology")
    files = []
    for path in sorted(source.iterdir()):
        if not path.is_file() or path.is_symlink():
            raise ValueError("Unexpected source artifact")
        payload = path.read_bytes()
        files.append(
            {
                "name": path.name,
                "sha256": sha(payload),
                "bytes": len(payload),
                "mtime_ns": path.stat().st_mtime_ns,
            }
        )
    receipt = {
        "schema_version": 1,
        "source_workspace": str(source.parent.resolve()),
        "order": [p.name for p in records],
        "json_mtime_ns": times,
        "files": files,
        "identity_sha256": sha(identity.read_bytes()),
    }
    write_once(target / "order-receipt.json", encode(receipt))
    for item in files:
        path = source / item["name"]
        payload = path.read_bytes()
        if (
            sha(payload) != item["sha256"]
            or path.stat().st_mtime_ns != item["mtime_ns"]
        ):
            raise ValueError("Source changed after order freeze")
        write_once(target / (item["name"] + ".gz"), gzip.compress(payload, mtime=0))
    identity_bytes = identity.read_bytes()
    if sha(identity_bytes) != receipt["identity_sha256"]:
        raise ValueError("Identity changed after order freeze")
    write_once(
        target / "process-identity.json.gz", gzip.compress(identity_bytes, mtime=0)
    )
    load_capture(target)


def load_capture(directory: Path) -> tuple[dict, list[dict]]:
    """Verify raw receipts and bind every --file occurrence to retained bytes."""
    receipt = parse((directory / "order-receipt.json").read_bytes())
    values = {}
    for item in receipt["files"]:
        value = gzip.decompress((directory / (item["name"] + ".gz")).read_bytes())
        if sha(value) != item["sha256"] or len(value) != item["bytes"]:
            raise ValueError("Raw artifact hash mismatch")
        if item["name"] in values:
            raise ValueError("Duplicate artifact")
        values[item["name"]] = value
    identity = gzip.decompress((directory / "process-identity.json.gz").read_bytes())
    if sha(identity) != receipt["identity_sha256"]:
        raise ValueError("Identity hash mismatch")
    rows = []
    if len(receipt["order"]) != len(set(receipt["order"])):
        raise ValueError("Duplicate command occurrence")
    for ordinal, name in enumerate(receipt["order"], 1):
        record = parse(values[name])
        inputs_raw = values[record["input_receipt"]]
        if sha(inputs_raw) != record["input_receipt_sha256"]:
            raise ValueError("Input receipt hash mismatch")
        inputs = parse(inputs_raw)
        if (
            inputs["argv"] != record["argv"]
            or inputs["capture_phase"] != "before subprocess.run"
        ):
            raise ValueError("Input receipt is not bound to pre-launch argv")
        expected = [
            i + 1 if arg == "--file" else i
            for i, arg in enumerate(record["argv"])
            if arg == "--file" or arg.startswith("--file=")
        ]
        if [item["argv_index"] for item in inputs["inputs"]] != expected:
            raise ValueError("Missing or duplicate --file input evidence")
        for item in inputs["inputs"]:
            argument = record["argv"][item["argv_index"]]
            if argument.removeprefix("--file=") != item["path"]:
                raise ValueError("Input path mismatch")
            payload = values[item["stored"]]
            if sha(payload) != item["sha256"] or len(payload) != item["bytes"]:
                raise ValueError("Input bytes mismatch")
        rows.append(
            {
                **record,
                "ordinal": ordinal,
                "record": name,
                "inputs": inputs["inputs"],
                "stdout": values[name[:-5] + ".stdout.log"],
                "stderr": values[name[:-5] + ".stderr.log"],
            }
        )
    return {
        "source_workspace": receipt["source_workspace"],
        "recorded_identity": parse(identity),
    }, rows


def classify(path: str, left, right) -> str:
    """Describe exact differences without erasing any or asserting platform defects."""
    if path in {
        "/stdout/value/changeId",
        "/stdout/value/deploymentObjects/invocationTargetInstance",
    } and all(
        isinstance(v, str) and LEGACY["UUID"].fullmatch(v) for v in (left, right)
    ):
        return "run-varying-UUID-field; retained as FAIL, not normalized"
    if path.startswith("/stdout/value/"):
        if (
            path.endswith(("/description", "/summary"))
            or path == "/stdout/value/info/title"
        ):
            return "OpenAPI-documentation-difference"
        if "/example" in path:
            return "OpenAPI-example-difference"
        if "/x-nanofaas-" in path:
            return "OpenAPI-vendor-extension-difference"
    return "unexplained-typed-value-or-shape-difference"


def at(value, pointer: str):
    """Resolve exact values, keeping missing distinct from null."""
    try:
        for part in pointer.strip("/").split("/"):
            key = part.replace("~1", "/").replace("~0", "~")
            value = value[int(key)] if isinstance(value, list) else value[key]
        return {"present": True, "value": value}
    except (KeyError, IndexError, TypeError, ValueError):
        return {"present": False}


def compare(left: Path, right: Path) -> dict:
    """Keep strict differences and separately establish captured input equivalence."""
    lm, lr = load_capture(left)
    rm, rr = load_capture(right)
    if len(lr) != len(rr):
        raise ValueError("Missing/extra chronological command")
    rows = []
    for a, b in zip(lr, rr, strict=True):
        av = LEGACY["normalized_argv"](a["argv"], lm["source_workspace"])
        bv = LEGACY["normalized_argv"](b["argv"], rm["source_workspace"])
        raw_argv_diff = LEGACY["differences"](av, bv, "/argv")
        bindings_a = [
            {k: i[k] for k in ("argv_index", "sha256", "bytes")} for i in a["inputs"]
        ]
        bindings_b = [
            {k: i[k] for k in ("argv_index", "sha256", "bytes")} for i in b["inputs"]
        ]
        inputs_equal = bindings_a == bindings_b
        if inputs_equal:
            for item in bindings_a:
                av[item["argv_index"]] = bv[item["argv_index"]] = {
                    "file_sha256": item["sha256"]
                }
        arg_diff = LEGACY["differences"](av, bv, "/content_bound_argv")
        output_diff = LEGACY["differences"](
            a["returncode"], b["returncode"], "/returncode"
        )
        formats = {}
        for stream in ("stdout", "stderr"):
            aa = LEGACY["decode_stream"](
                a[stream], a["argv"], lm["source_workspace"], stream
            )
            bb = LEGACY["decode_stream"](
                b[stream], b["argv"], rm["source_workspace"], stream
            )
            formats[stream] = {"left": aa["format"], "right": bb["format"]}
            lvalue, rvalue = (
                {stream: {"kind": aa["kind"], "value": aa["value"]}},
                {stream: {"kind": bb["kind"], "value": bb["value"]}},
            )
            for diff in LEGACY["differences"](lvalue, rvalue):
                x, y = at(lvalue, diff["path"]), at(rvalue, diff["path"])
                output_diff.append(
                    {
                        **diff,
                        "left_exact": x,
                        "right_exact": y,
                        "classification": classify(
                            diff["path"], x.get("value"), y.get("value")
                        )
                        if aa["kind"] == "openapi"
                        or diff["path"]
                        in {
                            "/stdout/value/changeId",
                            "/stdout/value/deploymentObjects/invocationTargetInstance",
                        }
                        else "unexplained-output-difference",
                    }
                )
        rows.append(
            {
                "ordinal": a["ordinal"],
                "command": LEGACY["command"](a["argv"]),
                "status": "FAIL"
                if output_diff or arg_diff or not inputs_equal
                else "PASS",
                "legacy_strict_argv_status": "FAIL" if raw_argv_diff else "PASS",
                "input_equivalence": "PASS" if inputs_equal else "FAIL",
                "input_binding_count": len(bindings_a),
                "bindings": {"left": bindings_a, "right": bindings_b},
                "content_bound_argv_status": "FAIL" if arg_diff else "PASS",
                "output_status": "FAIL" if output_diff else "PASS",
                "formats": formats,
                "raw_argv_differences": raw_argv_diff,
                "content_argv_differences": arg_diff,
                "output_differences": output_diff,
            }
        )
    return {
        "schema_version": 1,
        "status": "FAIL" if any(r["status"] == "FAIL" for r in rows) else "PASS",
        "scope": "New input observations only; historical verdicts unchanged",
        "limit": (
            "Pre-launch snapshots cannot prove absence of a subsequent "
            "external TOCTOU mutation. Classification never suppresses "
            "a difference or establishes a normative platform defect."
        ),
        "tool_sha256": sha(Path(__file__).read_bytes()),
        "legacy_tool_sha256": sha(
            Path(__file__).with_name("evolution-cli-output.py").read_bytes()
        ),
        "left": str(left),
        "right": str(right),
        "counts": dict(Counter(r["status"] for r in rows)),
        "rows": rows,
    }


def main() -> None:
    """Collect completed fixtures or compare verified captures offline."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    cap = sub.add_parser("capture")
    for name in ("source", "target", "identity"):
        cap.add_argument(name, type=Path)
    comp = sub.add_parser("compare")
    for name in ("left", "right", "output"):
        comp.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.action == "capture":
        capture(args.source, args.target, args.identity)
    else:
        report = compare(args.left, args.right)
        args.output.write_bytes(encode(report))
        print(json.dumps({"status": report["status"], "counts": report["counts"]}))


if __name__ == "__main__":
    main()
