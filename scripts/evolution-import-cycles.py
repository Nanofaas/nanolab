#!/usr/bin/env python3
"""Compare import-cycle changes using the same locked Grimp parser as CI.

Capture in separate processes with baseline/candidate import paths. Compare
both default static imports and the graph excluding type-checking imports.
"""

import argparse
import importlib.metadata
import json
from pathlib import Path

import grimp


def capture() -> dict:
    """Record adjacency, including function-local imports, in both modes."""
    result = {"grimp_version": importlib.metadata.version("grimp"), "graphs": {}}
    for mode, exclude in (("static", False), ("without_type_checking", True)):
        graph = grimp.build_graph(
            "nanolab", exclude_type_checking_imports=exclude, cache_dir=None
        )
        result["graphs"][mode] = {
            name: sorted(graph.find_modules_directly_imported_by(name))
            for name in sorted(graph.modules)
        }
    return result


def reachable(graph: dict, start: str, target: str) -> bool:
    """Check a path without depending on source ordering or recursion limits."""
    pending, visited = [start], set()
    while pending:
        node = pending.pop()
        if node == target:
            return True
        if node not in visited:
            visited.add(node)
            pending.extend(graph.get(node, []))
    return False


def new_cycles(before: dict, after: dict) -> list[dict]:
    """Find added edges closing any cycle, retaining existing cyclic edges."""
    failures = []
    for source, targets in sorted(after.items()):
        for target in sorted(set(targets) - set(before.get(source, []))):
            if reachable(after, target, source):
                failures.append({"added_edge": [source, target]})
    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("capture")
    compare = commands.add_parser("compare")
    compare.add_argument("baseline", type=Path)
    compare.add_argument("candidate", type=Path)
    args = parser.parse_args()
    if args.command == "capture":
        print(json.dumps(capture(), indent=2, sort_keys=True))
    else:
        before = json.loads(args.baseline.read_text())
        after = json.loads(args.candidate.read_text())
        if before["grimp_version"] != after["grimp_version"]:
            raise ValueError("Import graphs use different parser versions")
        result = {
            mode: new_cycles(before["graphs"][mode], graph)
            for mode, graph in after["graphs"].items()
        }
        print(json.dumps(result, indent=2, sort_keys=True))
        raise SystemExit(any(result.values()))
