#!/usr/bin/env python3
"""Compare frozen-metric clone signatures; read source only and emit JSON.

No Radon dependency: extract only the frozen tool's constants and reproduce its
token-window/line-union algorithm. Reconcile every file against saved metrics.
"""

from __future__ import annotations

import argparse
import ast
import gzip
import hashlib
import io
import json
import tokenize
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = Path("docs/testing/evolution-20261223")
PLATFORM = "packages/nanolab/src/nanolab/tasks/platform.py"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parameters(source: str) -> dict:
    names = {"ROOTS", "IGNORED", "MIN_TOKENS", "MIN_LINES"}
    constants = [
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id in names for t in node.targets)
    ]
    result = {}
    for node in constants:
        name = node.targets[0].id
        if name == "IGNORED":
            assert isinstance(node.value, ast.Set)
            result[name] = set()
            for value in node.value.elts:
                assert isinstance(value, ast.Attribute)
                assert (
                    isinstance(value.value, ast.Name) and value.value.id == "tokenize"
                )
                result[name].add(getattr(tokenize, value.attr))
        else:
            result[name] = ast.literal_eval(node.value)
    assert set(result) == names
    assert result["MIN_TOKENS"] == 50 and result["MIN_LINES"] == 5
    return result


def windows(source: str, config: dict):
    tokens = [
        t
        for t in tokenize.generate_tokens(io.StringIO(source).readline)
        if t.type not in config["IGNORED"]
    ]
    encoded = [f"{t.type}:{t.string}" for t in tokens]
    for index in range(len(tokens) - config["MIN_TOKENS"] + 1):
        first = tokens[index].start[0]
        last = tokens[index + config["MIN_TOKENS"] - 1].end[0]
        content = encoded[index : index + config["MIN_TOKENS"]]
        # Match the frozen JSON encoding exactly, including its default separators.
        signature = hashlib.sha256(
            json.dumps(content, ensure_ascii=True).encode()
        ).digest()
        yield signature, first, last, content


def source_hashes(root: Path, config: dict) -> dict:
    return {
        path.relative_to(root).as_posix(): sha(path.read_bytes())
        for folder in config["ROOTS"]
        for path in sorted((root / folder).rglob("*.py"))
    }


def scan(root: Path, config: dict, expected: dict, *, reconcile: bool = True) -> dict:
    occurrences = defaultdict(list)
    code_lines = {}
    for name in sorted(expected["files"]):
        source = (root / name).read_text()
        tokens = [
            t
            for t in tokenize.generate_tokens(io.StringIO(source).readline)
            if t.type not in config["IGNORED"]
        ]
        code_lines[name] = {
            line for t in tokens for line in range(t.start[0], t.end[0] + 1)
        }
        for signature, first, last, _content in windows(source, config):
            if last - first + 1 >= config["MIN_LINES"]:
                occurrences[signature].append((name, first, last))
    duplicates = {key for key, rows in occurrences.items() if len(rows) >= 2}
    duplicate_lines = defaultdict(set)
    for key in duplicates:
        for name, first, last in occurrences[key]:
            duplicate_lines[name].update(
                code_lines[name].intersection(range(first, last + 1))
            )
    files = {
        name: {"duplicate_lines": len(duplicate_lines[name]), "token_lines": len(lines)}
        for name, lines in code_lines.items()
    }
    if reconcile:
        for name, measured in files.items():
            for field, value in measured.items():
                assert value == expected["files"][name][field], (name, field, value)
        assert len(duplicates) == expected["totals"]["clone_windows"]
        assert (
            sum(v["duplicate_lines"] for v in files.values())
            == expected["totals"]["duplicate_lines"]
        )
    return {"occurrences": occurrences, "duplicates": duplicates, "files": files}


def locations(scan_result: dict, signature: bytes) -> list:
    return [
        {"file": name, "first_line": first, "last_line": last}
        for name, first, last in scan_result["occurrences"].get(signature, [])
    ]


def detail(signature: bytes, before: dict, after: dict) -> dict:
    return {
        "sha256": signature.hex(),
        "baseline": locations(before, signature),
        "final": locations(after, signature),
    }


def self_test(config: dict) -> None:
    source = "\n".join([f"v{i} = {i}" for i in range(16)] + ["pass", "pass"]) + "\n"
    rows = list(windows(source, config))
    assert len(rows) == 1 and rows[0][1:3] == (1, 18)
    commented = "# ignored\n" + source
    assert next(windows(commented, config))[0] == rows[0][0]
    assert next(windows(source.replace("v0 = 0", "v0 = 9"), config))[0] != rows[0][0]
    names = list("abcdefghijklmnopqrstuvw")
    short = "v = (-" + " + ".join(names) + ")\n"
    long = "v = (\n-" + "\n+ ".join(names) + "\n)\n"
    short_rows, long_rows = list(windows(short, config)), list(windows(long, config))
    assert len(short_rows) == len(long_rows) == 1
    assert short_rows[0][0] == long_rows[0][0]
    assert short_rows[0][2] - short_rows[0][1] + 1 < config["MIN_LINES"]
    assert long_rows[0][2] - long_rows[0][1] + 1 >= config["MIN_LINES"]


def audit(baseline: Path, final: Path, *, current: bool = False) -> dict:
    evidence = final / EVIDENCE
    metric_tool = final / "scripts/evolution-metrics.py"
    current_tool = metric_tool.read_bytes()
    archived_tool = gzip.decompress(
        (evidence / "baseline-metric-tool.txt.gz").read_bytes()
    )
    config = parameters(current_tool.decode())
    assert parameters(archived_tool.decode()) == config
    assert ast.dump(ast.parse(current_tool)) == ast.dump(ast.parse(archived_tool))
    self_test(config)
    metric_paths = [evidence / f"{name}-metrics.json" for name in ("baseline", "final")]
    saved = [json.loads(path.read_text()) for path in metric_paths]
    assert [s["tool_sha256"] for s in saved] == [sha(archived_tool), sha(current_tool)]
    manifest_path = evidence / "final-source-sha256.json"
    manifest = json.loads(manifest_path.read_text())
    baseline_hashes = source_hashes(baseline, config)
    assert set(baseline_hashes) == set(saved[0]["files"])
    assert set(manifest) == set(saved[1]["files"])
    final_hashes = source_hashes(final, config)
    if not current:
        assert final_hashes == manifest, "Final production differs from frozen manifest"
    before = scan(baseline, config, saved[0])
    final_expected = {"files": final_hashes} if current else saved[1]
    after = scan(final, config, final_expected, reconcile=not current)
    new = after["duplicates"] - before["duplicates"]
    removed = before["duplicates"] - after["duplicates"]
    shared = before["duplicates"] & after["duplicates"]
    # Re-scan only for changed clone identities, including windows below five lines.
    # This separates novel token content from line-threshold eligibility changes.
    unrestricted = {"baseline": defaultdict(list), "final": defaultdict(list)}
    contents = {}
    for label, root, metric in (
        ("baseline", baseline, saved[0]),
        ("final", final, final_expected),
    ):
        for name in sorted(metric["files"]):
            for key, first, last, content in windows((root / name).read_text(), config):
                if key in new | removed:
                    unrestricted[label][key].append(
                        {"file": name, "first_line": first, "last_line": last}
                    )
                    contents[key] = content
    changed = []
    for key in sorted(shared):
        b = Counter(row[0] for row in before["occurrences"][key])
        f = Counter(row[0] for row in after["occurrences"][key])
        if b != f:
            changed.append(
                detail(key, before, after)
                | {"baseline_file_counts": dict(b), "final_file_counts": dict(f)}
            )
    assert source_hashes(final, config) == final_hashes, (
        "Final production changed during scan"
    )
    assert source_hashes(baseline, config) == baseline_hashes, (
        "Baseline changed during scan"
    )
    return {
        "schema_version": 1,
        "provenance": {
            "baseline_root": str(baseline),
            "final_root": str(final),
            "audit_script_sha256": sha(Path(__file__).read_bytes()),
            "metric_tool_sha256": sha(current_tool),
            "baseline_metric_tool_sha256": sha(archived_tool),
            "metric_tool_asts_identical": True,
            "input_sha256": {
                str(p.relative_to(final)): sha(p.read_bytes())
                for p in [*metric_paths, manifest_path]
            },
            "baseline_source_sha256": baseline_hashes,
            "final_manifest_verified_before_and_after": final_hashes == manifest,
            "final_source_sha256": final_hashes,
            "final_sources_stable_during_scan": True,
            "changes_from_frozen_manifest": {
                name: {"frozen": manifest.get(name), "current": final_hashes.get(name)}
                for name in sorted(manifest.keys() | final_hashes.keys())
                if manifest.get(name) != final_hashes.get(name)
            },
        },
        "algorithm": {
            "roots": config["ROOTS"],
            "min_tokens": config["MIN_TOKENS"],
            "min_lines": config["MIN_LINES"],
            "ignored_tokens": [tokenize.tok_name[n] for n in sorted(config["IGNORED"])],
            "signature": "SHA256(json.dumps([token-type:token-string], ensure_ascii=True).encode())",
            "duplicate_rule": "at least two qualifying occurrences, including same-file/overlapping windows",
            "self_test": "PASS",
            "every_file_metric_reconciled": not current,
            "baseline_every_file_metric_reconciled": True,
            "final_metric_differences_from_saved": {
                name: {
                    field: {
                        "saved": saved[1]["files"].get(name, {}).get(field),
                        "current": value,
                    }
                    for field, value in measured.items()
                    if value != saved[1]["files"].get(name, {}).get(field)
                }
                for name, measured in after["files"].items()
                if any(
                    value != saved[1]["files"].get(name, {}).get(field)
                    for field, value in measured.items()
                )
            },
        },
        "summary": {
            "baseline_duplicate_lines": sum(
                f["duplicate_lines"] for f in before["files"].values()
            ),
            "final_duplicate_lines": sum(
                f["duplicate_lines"] for f in after["files"].values()
            ),
            "baseline_duplicate_signatures": len(before["duplicates"]),
            "final_duplicate_signatures": len(after["duplicates"]),
            "shared_duplicate_signatures": len(shared),
            "new_duplicate_signatures": len(new),
            "removed_duplicate_signatures": len(removed),
            "shared_signatures_with_changed_file_occurrence_counts": len(changed),
        },
        "signature_sets": {
            "baseline": sorted(k.hex() for k in before["duplicates"]),
            "final": sorted(k.hex() for k in after["duplicates"]),
        },
        "new_duplicate_details": [
            detail(k, before, after)
            | {"baseline_all_spans": unrestricted["baseline"][k], "tokens": contents[k]}
            for k in sorted(new)
        ],
        "removed_duplicate_details": [
            detail(k, before, after)
            | {"final_all_spans": unrestricted["final"][k], "tokens": contents[k]}
            for k in sorted(removed)
        ],
        "shared_signature_file_changes": changed,
        "platform_final_clone_details": [
            detail(k, before, after)
            for k in sorted(after["duplicates"])
            if any(r[0] == PLATFORM for r in after["occurrences"][k])
        ],
        "file_duplicate_line_changes": {
            name: {
                "baseline": before["files"].get(name, {}).get("duplicate_lines", 0),
                "final": after["files"].get(name, {}).get("duplicate_lines", 0),
            }
            for name in sorted(before["files"].keys() | after["files"].keys())
            if before["files"].get(name, {}).get("duplicate_lines", 0)
            != after["files"].get(name, {}).get("duplicate_lines", 0)
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--baseline", type=Path, default=Path("/tmp/nanolab-evolution-baseline-code")
    )
    parser.add_argument("--final-root", type=Path, default=ROOT)
    parser.add_argument(
        "--current",
        action="store_true",
        help="Audit current sources, recording differences from the older frozen manifest",
    )
    args = parser.parse_args()
    print(
        json.dumps(
            audit(
                args.baseline.resolve(), args.final_root.resolve(), current=args.current
            ),
            indent=2,
            sort_keys=True,
        )
    )
