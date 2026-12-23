#!/usr/bin/env python3
"""Frozen exact-token clone, Radon CC and SLOC measurements for evolution v1.

Run with Radon 6.0.1 on PYTHONPATH. Outputs JSON to stdout; reads source only.
See docs/testing/evolution-20261223/protocol.md for scope and interpretation.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import tokenize
from collections import defaultdict
from pathlib import Path

from radon.complexity import cc_visit
from radon.raw import analyze

ROOTS = ("packages/nanolab/src/nanolab", "packages/tui-toolkit/src/tui_toolkit")
AREA = {
    "packages/nanolab/src/nanolab/tasks/loadtest/__init__.py",
    "packages/nanolab/src/nanolab/tasks/loadtest/concurrency.py",
    "packages/nanolab/src/nanolab/tasks/loadtest/resources.py",
    "packages/nanolab/src/nanolab/tasks/platform.py",
    "packages/nanolab/src/nanolab/tasks/validation/workflow.py",
    "packages/nanolab/src/nanolab/plans/loadtest.py",
}
IGNORED = {
    tokenize.ENCODING,
    tokenize.ENDMARKER,
    tokenize.NEWLINE,
    tokenize.NL,
    tokenize.INDENT,
    tokenize.DEDENT,
    tokenize.COMMENT,
}
MIN_TOKENS = 50
MIN_LINES = 5


def measure(root: Path, extra_area: list[str]) -> dict:
    """Measure every production file, counting clone line unions once per file."""
    occurrences = defaultdict(list)
    files = {}
    functions = []
    code_lines = {}
    for folder in ROOTS:
        for path in sorted((root / folder).rglob("*.py")):
            name = path.relative_to(root).as_posix()
            source = path.read_text()
            raw = analyze(source)
            files[name] = {"sloc": raw.sloc, "physical_lines": raw.loc}
            tokens = [
                t
                for t in tokenize.generate_tokens(io.StringIO(source).readline)
                if t.type not in IGNORED
            ]
            code_lines[name] = {
                line for t in tokens for line in range(t.start[0], t.end[0] + 1)
            }
            encoded = [f"{t.type}:{t.string}" for t in tokens]
            for index in range(len(tokens) - MIN_TOKENS + 1):
                first = tokens[index].start[0]
                last = tokens[index + MIN_TOKENS - 1].end[0]
                if last - first + 1 < MIN_LINES:
                    continue
                key = hashlib.sha256(
                    json.dumps(
                        encoded[index : index + MIN_TOKENS], ensure_ascii=True
                    ).encode()
                ).digest()
                occurrences[key].append((name, first, last))
            for block in cc_visit(source):
                # Radon emits class blocks with methods; functions carry closures.
                candidates = getattr(block, "methods", [block])
                pending = list(candidates)
                while pending:
                    item = pending.pop()
                    functions.append(
                        {
                            "file": name,
                            "name": item.name,
                            "line": item.lineno,
                            "cc": item.complexity,
                        }
                    )
                    pending.extend(getattr(item, "closures", ()))
    duplicates = defaultdict(set)
    clone_windows = 0
    for matches in occurrences.values():
        if len(matches) < 2:
            continue
        clone_windows += 1
        for name, first, last in matches:
            duplicates[name].update(
                code_lines[name].intersection(range(first, last + 1))
            )
    for name, data in files.items():
        data["duplicate_lines"] = len(duplicates[name])
        data["token_lines"] = len(code_lines[name])
    area = AREA | set(extra_area)
    return {
        "schema_version": 1,
        "tool_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "radon_version": "6.0.1",
        "clone_min_tokens": MIN_TOKENS,
        "clone_min_lines": MIN_LINES,
        "files": files,
        "functions": functions,
        "totals": {
            "files": len(files),
            "functions": len(functions),
            "sloc": sum(d["sloc"] for d in files.values()),
            "token_lines": sum(d["token_lines"] for d in files.values()),
            "duplicate_lines": sum(d["duplicate_lines"] for d in files.values()),
            "clone_windows": clone_windows,
            "cc_over_15": sum(f["cc"] > 15 for f in functions),
            "cc_max": max((f["cc"] for f in functions), default=0),
            "area_sloc": sum(files[n]["sloc"] for n in area),
        },
        "area": sorted(area),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--extra-area", action="append", default=[])
    args = parser.parse_args()
    print(json.dumps(measure(args.root, args.extra_area), indent=2, sort_keys=True))
