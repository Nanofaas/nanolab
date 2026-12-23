#!/usr/bin/env python3
"""Freeze raw CLI evidence and compare bounded command/output contracts offline.

No commands in the evidence are executed. Version 1 preserves temporary input
paths and changeId values; neither is an authorized normalization. JSON object
order is semantic. Only the OpenAPI command permits typed YAML/JSON decoding.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

import yaml

VERSION = 1
MAIN_CLASS = "it.unimib.datai.nanofaas.cli.NanofaasCli"
UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")
TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z\Z")


def sha(payload: bytes) -> str:
    """Hash original bytes, including EOF and whitespace."""
    return hashlib.sha256(payload).hexdigest()


def encode(value: object) -> bytes:
    """Encode deterministic report JSON; never apply this to captured bytes."""
    return (
        json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
        + "\n"
    ).encode()


def unique_object(pairs):
    """Reject duplicate keys instead of silently losing evidence."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate mapping key: {key}")
        result[key] = value
    return result


def parse_json(raw: bytes | str):
    """Read JSON without duplicate keys or non-finite numbers."""

    def reject(value):
        raise ValueError(f"Non-finite JSON number: {value}")

    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject)


class ContractLoader(yaml.SafeLoader):
    """Read JSON-compatible OpenAPI YAML without timestamp coercion."""

    def construct_mapping(self, node, deep=False):
        """Retain string keys and reject duplicate OpenAPI mappings."""
        pairs = [
            (self.construct_object(k, deep=deep), self.construct_object(v, deep=deep))
            for k, v in node.value
        ]
        if any(not isinstance(key, str) for key, _value in pairs):
            raise ValueError("OpenAPI mapping keys must be strings")
        return unique_object(pairs)


ContractLoader.yaml_implicit_resolvers = {
    key: [
        (tag, pattern)
        for tag, pattern in rules
        if tag not in {"tag:yaml.org,2002:timestamp", "tag:yaml.org,2002:bool"}
    ]
    for key, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
ContractLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|false|True|False|TRUE|FALSE)$"),
    list("tTfF"),
)


def write_once(path: Path, payload: bytes) -> None:
    """Refuse to replace an earlier receipt or raw capture with different bytes."""
    if path.exists():
        if path.read_bytes() != payload:
            raise ValueError(f"Refusing to overwrite frozen evidence: {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def freeze_order(source: Path, target: Path, identity: Path, expected: int) -> dict:
    """Persist source JSON mtime_ns order and hashes before copying any file."""
    records = sorted(
        source.glob("*.json"), key=lambda p: (p.stat().st_mtime_ns, p.name)
    )
    if len(records) != expected:
        raise ValueError(f"Expected {expected} command records, found {len(records)}")
    rows, names, times = [], set(), set()
    for ordinal, path in enumerate(records, 1):
        if not re.fullmatch(r"[0-9a-f]{32}\.json", path.name):
            raise ValueError(f"Unexpected command metadata filename: {path.name}")
        stamp = path.stat().st_mtime_ns
        if stamp in times:
            raise ValueError("Ambiguous command chronology: duplicate JSON mtime_ns")
        times.add(stamp)
        record = parse_json(path.read_bytes())
        if (
            set(record) != {"argv", "returncode"}
            or not isinstance(record["argv"], list)
            or not all(isinstance(a, str) for a in record["argv"])
            or type(record["returncode"]) is not int
        ):
            raise ValueError(f"Malformed command record: {path.name}")
        files = []
        for item in (
            path,
            path.with_name(path.stem + ".stdout.log"),
            path.with_name(path.stem + ".stderr.log"),
        ):
            stat = item.stat()
            raw = item.read_bytes()
            if (item.stat().st_mtime_ns, len(raw)) != (stat.st_mtime_ns, stat.st_size):
                raise ValueError(f"Changing source file: {item}")
            files.append(
                {
                    "name": item.name,
                    "mtime_ns": stat.st_mtime_ns,
                    "bytes": len(raw),
                    "sha256": sha(raw),
                }
            )
            names.add(item.name)
        rows.append(
            {
                "ordinal": ordinal,
                "record": path.name,
                "json_mtime_ns": stamp,
                "files": files,
            }
        )
    if names != {p.name for p in source.iterdir()}:
        raise ValueError("Unrecorded, missing or orphan capture files")
    identity_raw = identity.read_bytes()
    receipt = {
        "schema_version": VERSION,
        "source": str(source.resolve()),
        "ordering": "ascending original command JSON st_mtime_ns; ties rejected",
        "records": rows,
        "identity_source": str(identity.resolve()),
        "identity_sha256": sha(identity_raw),
        "identity_bytes": len(identity_raw),
    }
    write_once(target / "order-receipt.json", encode(receipt))
    return receipt


def capture(source: Path, target: Path, identity: Path, expected: int = 18) -> dict:
    """Copy losslessly only after the immutable chronology receipt is written."""
    receipt = freeze_order(source, target, identity, expected)
    files = []
    for row in receipt["records"]:
        for item in row["files"]:
            path = source / item["name"]
            raw = path.read_bytes()
            if (
                sha(raw) != item["sha256"]
                or path.stat().st_mtime_ns != item["mtime_ns"]
            ):
                raise ValueError(f"Source changed after order freeze: {path}")
            packed = gzip.compress(raw, mtime=0)
            stored = item["name"] + ".gz"
            write_once(target / stored, packed)
            if gzip.decompress((target / stored).read_bytes()) != raw:
                raise ValueError(f"Non-lossless copy: {path}")
            files.append(
                {
                    **item,
                    "stored": stored,
                    "stored_sha256": sha(packed),
                    "stored_bytes": len(packed),
                }
            )
    identity_raw = identity.read_bytes()
    if sha(identity_raw) != receipt["identity_sha256"]:
        raise ValueError("Identity record changed after order freeze")
    if {p.name for p in source.iterdir()} != {item["name"] for item in files}:
        raise ValueError("Source file set changed after order freeze")
    write_once(
        target / "process-identity.json.gz", gzip.compress(identity_raw, mtime=0)
    )
    manifest = {
        "schema_version": VERSION,
        "source_workspace": str(source.parent.resolve()),
        "order_receipt_sha256": sha(encode(receipt)),
        "files": files,
        "identity": {"stored": "process-identity.json.gz", "sha256": sha(identity_raw)},
        "limits": (
            "Command metadata/stdout/stderr only; --file inputs not captured "
            "by recorder. No live process or client artifact verification performed."
        ),
    }
    write_once(target / "manifest.json", encode(manifest))
    return manifest


def load_capture(directory: Path) -> tuple[dict, list[dict]]:
    """Verify every byte manifest before interpreting recorded commands."""
    manifest = parse_json((directory / "manifest.json").read_bytes())
    receipt_raw = (directory / "order-receipt.json").read_bytes()
    if sha(receipt_raw) != manifest["order_receipt_sha256"]:
        raise ValueError("Order receipt hash mismatch")
    receipt = parse_json(receipt_raw)
    values = {}
    for item in manifest["files"]:
        if item["name"] in values:
            raise ValueError("Duplicate manifest file")
        packed = (directory / item["stored"]).read_bytes()
        raw = gzip.decompress(packed)
        if (sha(raw), sha(packed), len(raw), len(packed)) != (
            item["sha256"],
            item["stored_sha256"],
            item["bytes"],
            item["stored_bytes"],
        ):
            raise ValueError(f"Capture integrity mismatch: {item['name']}")
        values[item["name"]] = raw
    identity = gzip.decompress(
        (directory / manifest["identity"]["stored"]).read_bytes()
    )
    if (
        sha(identity) != manifest["identity"]["sha256"]
        or sha(identity) != receipt["identity_sha256"]
    ):
        raise ValueError("Identity integrity mismatch")
    manifest["recorded_identity"] = parse_json(identity)
    rows, seen, stamps = [], set(), []
    for ordinal, entry in enumerate(receipt["records"], 1):
        if entry["ordinal"] != ordinal:
            raise ValueError("Broken receipt sequence")
        if entry["record"] in seen:
            raise ValueError("Duplicate receipt occurrence")
        seen.add(entry["record"])
        stamps.append(entry["json_mtime_ns"])
        for item in entry["files"]:
            if sha(values[item["name"]]) != item["sha256"]:
                raise ValueError("Order receipt/capture hash mismatch")
        name = entry["record"]
        rows.append(
            {
                **parse_json(values[name]),
                "record": name,
                "ordinal": ordinal,
                "stdout": values[name[:-5] + ".stdout.log"],
                "stderr": values[name[:-5] + ".stderr.log"],
            }
        )
    if stamps != sorted(set(stamps)):
        raise ValueError("Ambiguous receipt chronology")
    if set(values) != {
        item["name"] for entry in receipt["records"] for item in entry["files"]
    }:
        raise ValueError("Unrecorded manifest files")
    return manifest, rows


def normalize_path(value: str, workspace: str) -> str:
    """Replace only the captured workspace and its generated distribution run ID."""
    value = value.replace(workspace + "/", "<workspace>/")
    return re.sub(
        r"(<workspace>/runs/)cli-distribution-[0-9a-f]{32}(?=/)", r"\1<run-id>", value
    )


def normalized_argv(argv: list[str], workspace: str) -> list:
    """Retain all arguments; parse only an explicit JSON --data argument."""
    result = [normalize_path(a, workspace) for a in argv]
    for i, arg in enumerate(argv[:-1]):
        if arg == "--data":
            result[i + 1] = {"json_data": parse_json(argv[i + 1])}
    return result


def command(argv: list[str]) -> list[str]:
    """Name the actual CLI operation without using recorder UUIDs as identity."""
    if MAIN_CLASS not in argv:
        raise ValueError("Expected the recorded official Java CLI main class")
    tail = argv[argv.index(MAIN_CLASS) + 1 :]
    if tail[:1] == ["--endpoint"]:
        tail = tail[2:]
    return tail


def decode_stream(raw: bytes, argv: list[str], workspace: str, stream: str) -> dict:
    """Decode only explicit contract formats; keep text/EOF bytes significant."""
    text = raw.decode("utf-8")
    operation = command(argv)
    normalized = []
    if stream == "stdout" and operation == ["control-plane", "contract"]:
        if text.lstrip().startswith("{"):
            value, form = parse_json(text), "json"
        else:
            value, form = yaml.load(text, Loader=ContractLoader), "yaml"
        if not isinstance(value, dict) or not isinstance(value.get("openapi"), str):
            raise ValueError("Expected a typed OpenAPI object")
        encode(value)  # Reject values outside the JSON-compatible type model.
        return {
            "kind": "openapi",
            "format": form,
            "value": value,
            "normalizations": ["explicit typed OpenAPI YAML/JSON decoding"],
        }
    if stream == "stdout" and text.lstrip().startswith(("{", "[")):
        value = parse_json(text)
        if isinstance(value, dict):
            if (
                operation[:1] == ["invoke"]
                and isinstance(value.get("executionId"), str)
                and UUID.fullmatch(value["executionId"])
            ):
                value["executionId"] = "<execution-id>"
                normalized.append("top-level invocation executionId")
            if (
                operation[:3] == ["control-plane", "config", "patch"]
                and isinstance(value.get("appliedAt"), str)
                and TIMESTAMP.fullmatch(value["appliedAt"])
            ):
                value["appliedAt"] = "<timestamp>"
                normalized.append("top-level config patch appliedAt")
        return {
            "kind": "json",
            "format": "json",
            "value": value,
            "normalizations": ["JSON object key order", *normalized],
        }
    return {
        "kind": "text",
        "format": "text",
        "value": normalize_path(text, workspace),
        "normalizations": ["exact captured workspace/run prefix only"],
    }


def differences(left, right, path: str = "") -> list[dict]:
    """Report typed structural differences without coercing booleans or missing keys."""
    if encode(left) == encode(right):
        return []
    if isinstance(left, dict) and isinstance(right, dict):
        rows = []
        for key in sorted(left.keys() | right.keys()):
            child = path + "/" + key.replace("~", "~0").replace("/", "~1")
            if key not in left or key not in right:
                rows.append(
                    {
                        "path": child,
                        "difference": "missing key",
                        "left_present": key in left,
                        "right_present": key in right,
                    }
                )
            else:
                rows.extend(differences(left[key], right[key], child))
        return rows
    if isinstance(left, list) and isinstance(right, list) and len(left) == len(right):
        return [
            row
            for i, (a, b) in enumerate(zip(left, right, strict=True))
            for row in differences(a, b, path + f"/{i}")
        ]
    return [
        {
            "path": path or "/",
            "left_preview": encode(left).decode()[:300],
            "right_preview": encode(right).decode()[:300],
            "left_sha256": sha(encode(left)),
            "right_sha256": sha(encode(right)),
        }
    ]


def compare(left: Path, right: Path) -> dict:
    """Compare chronological occurrences, preserving differences and evidence gaps."""
    lm, lr = load_capture(left)
    rm, rr = load_capture(right)
    rows = []
    for index in range(max(len(lr), len(rr))):
        if index >= min(len(lr), len(rr)):
            rows.append(
                {
                    "ordinal": index + 1,
                    "status": "FAIL",
                    "output_status": "FAIL",
                    "differences": [{"difference": "missing/extra command occurrence"}],
                }
            )
            continue
        a, b = lr[index], rr[index]
        diff = differences(
            normalized_argv(a["argv"], lm["source_workspace"]),
            normalized_argv(b["argv"], rm["source_workspace"]),
            "/argv",
        )
        output_diff = differences(a["returncode"], b["returncode"], "/returncode")
        formats, normalizations = {}, {}
        for stream in ("stdout", "stderr"):
            try:
                av = decode_stream(a[stream], a["argv"], lm["source_workspace"], stream)
                bv = decode_stream(b[stream], b["argv"], rm["source_workspace"], stream)
                formats[stream] = {
                    "left": av["format"],
                    "right": bv["format"],
                    "different": av["format"] != bv["format"],
                }
                normalizations[stream] = sorted(
                    set(av["normalizations"] + bv["normalizations"])
                )
                output_diff.extend(
                    differences(
                        {"kind": av["kind"], "value": av["value"]},
                        {"kind": bv["kind"], "value": bv["value"]},
                        "/" + stream,
                    )
                )
            except (ValueError, TypeError, yaml.YAMLError, UnicodeError) as error:
                output_diff.append({"path": "/" + stream, "parse_error": str(error)})
        files = any(arg == "--file" for arg in a["argv"] + b["argv"])
        rows.append(
            {
                "ordinal": index + 1,
                "left_record": a["record"],
                "right_record": b["record"],
                "command": command(a["argv"])[:6],
                "output_status": "FAIL" if output_diff else "PASS",
                "argv_status": "FAIL" if diff else "PASS",
                "input_file_evidence": "BLOCKED: input bytes not recorded"
                if files
                else "not applicable",
                "status": "FAIL"
                if diff or output_diff
                else "BLOCKED"
                if files
                else "PASS",
                "formats": formats,
                "normalizations": normalizations,
                "differences": diff + output_diff,
                "raw_equal": {s: a[s] == b[s] for s in ("stdout", "stderr")},
            }
        )
    counts = dict(Counter(r["status"] for r in rows))
    return {
        "schema_version": VERSION,
        "comparator_sha256": sha(Path(__file__).read_bytes()),
        "scope": "Recorded CLI occurrences; no full parity or performance claim",
        "left": str(left),
        "right": str(right),
        "status": "FAIL"
        if counts.get("FAIL")
        else "BLOCKED"
        if counts.get("BLOCKED")
        else "PASS",
        "counts": counts,
        "output_counts": dict(Counter(r["output_status"] for r in rows)),
        "rows": rows,
        "recorded_process_identities": {
            "left": lm["recorded_identity"],
            "right": rm["recorded_identity"],
        },
        "controls": {
            "official_java_client_and_same_function_image": (
                "operator-supplied; classpath and observed image outputs retained"
            ),
            "identity_limit": (
                "Copied recorded process identity; no new runtime verification"
            ),
            "normalization_limit": (
                "Temporary input file paths and changeId are preserved; "
                "no arbitrary UUID stripping"
            ),
        },
    }


def main() -> None:
    """Capture local evidence or emit a deterministic comparison; never execute it."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    cap = sub.add_parser("capture")
    cap.add_argument("source", type=Path)
    cap.add_argument("target", type=Path)
    cap.add_argument("identity", type=Path)
    cap.add_argument("--expected", type=int, default=18)
    comp = sub.add_parser("compare")
    comp.add_argument("left", type=Path)
    comp.add_argument("right", type=Path)
    comp.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.action == "capture":
        manifest = capture(args.source, args.target, args.identity, args.expected)
        print(f"Captured {len(manifest['files'])} raw files after freezing chronology")
    else:
        result = compare(args.left, args.right)
        args.output.write_bytes(encode(result))
        print(
            json.dumps(
                {
                    "status": result["status"],
                    "counts": result["counts"],
                    "output_counts": result["output_counts"],
                },
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    main()
