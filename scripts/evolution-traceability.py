#!/usr/bin/env python3
"""Read-only, bounded NanoLab traceability discovery; never import the product.

Generate with --write; verify the reviewed dispatch inventory with --check.
Only NanoLab AST, local CI YAML, and existing evidence files are read. No plan,
executor, external source checkout, network client or subprocess is invoked.
"""

from __future__ import annotations

import argparse
import ast
import gzip
import hashlib
import json
import tomllib
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path("packages/nanolab/src/nanolab")
EVIDENCE = Path("docs/testing/evolution-20261223")
INITIAL = "07cf32ad8fe8c041ce09e4750190c4aac4473b4e"
ARCHIVE = Path("/tmp/nanolab-evolution-baseline-code")
SAMPLER_SURFACES = frozenset(
    {
        "tasks/loadtest/sampling.py",
        "tasks/loadtest/concurrency.py",
        "tasks/loadtest/resources.py",
        "tasks/loadtest/autoscaling.py",
    }
)
SURFACE_DIRS = {
    "app",
    "cli",
    "tui",
    "application",
    "plans",
    "config",
    "comparison",
    "release",
    "workspace",
    "runner",
}
BOUNDARY_FILES = {
    "runner/__init__.py",
    "runner/soak.py",
    "plans/dispatch.py",
    "plans/soak.py",
    "cli/product.py",
    "tui/app.py",
    "config/scenario.py",
    "config/heap_analysis.py",
}


def experiment_imports(tree: ast.AST, source: str) -> list[dict]:
    """Classify direct experiment imports by scope, without importing modules.

    A deferred import is not proof of transitive isolation. Config imports are
    classified separately from plan/task/infrastructure execution dependencies.
    """
    rows = []

    def visit(node: ast.AST, scope: str, guards: tuple[str, ...]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            scope = "function-local"
        if isinstance(node, ast.If):
            guards = (*guards, ast.unparse(node.test))
        if isinstance(node, ast.ImportFrom):
            targets = [(node.module or "", [alias.name for alias in node.names])]
        elif isinstance(node, ast.Import):
            targets = [(alias.name, []) for alias in node.names]
        else:
            targets = []
        for module, names in targets:
            if not module.startswith("nanolab.") or not any(
                word in module for word in ("one_shot", "soak", "heap_analysis")
            ):
                continue
            config = module.startswith("nanolab.config.")
            rows.append(
                {
                    "source": source,
                    "line": node.lineno,
                    "module": module,
                    "names": names,
                    "scope": scope,
                    "guards": list(guards),
                    "classification": (
                        "declarative-config-or-helper"
                        if config
                        else "experiment-execution-dependency"
                    ),
                    "eager_execution_dependency": (
                        not config and scope == "module" and not guards
                    ),
                }
            )
        for child in ast.iter_child_nodes(node):
            visit(child, scope, guards)

    visit(tree, "module", ())
    return rows


def digest(value: str) -> str:
    """Fingerprint text without depending on timestamps or absolute paths."""
    return hashlib.sha256(value.encode()).hexdigest()


def encoded(value: object) -> str:
    """Serialize stable, human-readable evidence."""
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def read_artifact(path: Path) -> str:
    """Read logical artifact bytes, falling back to lossless gzip storage."""
    if path.is_file():
        return path.read_bytes().decode("utf-8")
    return gzip.decompress(Path(str(path) + ".gz").read_bytes()).decode("utf-8")


def write_artifact(path: Path, text: str) -> None:
    """Keep an existing gzip storage choice without changing content hashes."""
    packed = Path(str(path) + ".gz")
    payload = text.encode("utf-8")
    if packed.is_file() and not path.exists():
        packed.write_bytes(gzip.compress(payload, mtime=0))
    else:
        path.write_bytes(payload)


def read_json(path: Path):
    """Read a local JSON artifact."""
    return json.loads(read_artifact(path))


def call_name(node: ast.Call) -> str:
    """Return a syntactic call target, without resolving or importing it."""
    return ast.unparse(node.func)


def discover(root: Path, *, historical: bool = False) -> dict:
    """Inventory dispatch modules, workflow constructors and explicit exports.

    Whole normalized AST digests are intentionally conservative review guards,
    not API compatibility or branch coverage claims. Scanning every NanoLab
    Python file finds newly added workflow modules outside the known folders.
    The historical archive keeps its original projection. Candidate discovery
    additionally guards the four explicitly reviewed sampler implementation files.
    """
    modules = {}
    commands = {}
    python_entries = []
    branches = []
    import_boundary = []
    for path in sorted((root / SOURCE).rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(), filename=relative)
        if path.relative_to(root / SOURCE).as_posix() in BOUNDARY_FILES:
            import_boundary.extend(experiment_imports(tree, relative))
        nodes = list(ast.walk(tree))
        calls = [node for node in nodes if isinstance(node, ast.Call)]
        constructors = sorted(
            {
                call_name(node)
                for node in calls
                if call_name(node).split(".")[-1] in {"Workflow", "Steps"}
                or (
                    call_name(node).split(".")[-1].startswith("build_")
                    and any(word in call_name(node) for word in ("plan", "workflow"))
                )
            }
        )
        exported = [
            ast.unparse(node)
            for node in nodes
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)
        ]
        mains = [
            ast.unparse(node.test)
            for node in nodes
            if isinstance(node, ast.If) and "__name__" in ast.unparse(node.test)
        ]
        registration = any(
            isinstance(node.func, ast.Attribute)
            and node.func.attr in {"command", "add_typer"}
            for node in calls
        )
        watched = (
            path.relative_to(root / SOURCE).parts[0] in SURFACE_DIRS
            or (
                not historical
                and path.relative_to(root / SOURCE).as_posix() in SAMPLER_SURFACES
            )
            or constructors
            or exported
            or mains
            or registration
        )
        if not watched:
            continue
        modules[relative] = digest(ast.dump(tree, include_attributes=False))
        if constructors or exported or mains:
            python_entries.append(
                {
                    "source": relative,
                    "workflow_calls": constructors,
                    "explicit_exports": exported,
                    "module_execution": mains,
                    "classification": "syntactic candidate; public API status unproven",
                }
            )
        groups = {}
        for node in calls:
            if isinstance(node.func, ast.Attribute) and node.func.attr == "add_typer":
                names = [
                    kw.value.value
                    for kw in node.keywords
                    if kw.arg == "name" and isinstance(kw.value, ast.Constant)
                ]
                if names and node.args:
                    groups[ast.unparse(node.args[0])] = str(names[0])
                    commands[str(names[0])] = {"source": relative, "kind": "group"}
        for node in calls:
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "command"
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                owner = ast.unparse(node.func.value)
                name = " ".join(
                    filter(None, (groups.get(owner, ""), str(node.args[0].value)))
                )
                commands[name] = {"source": relative, "kind": "command"}
        # Conditions, dispatch dictionaries, errors and builder calls remain
        # inspectable; the module digest also guards new unconditional branches.
        for node in nodes:
            if isinstance(node, (ast.If, ast.IfExp)):
                kind, expression = "condition", ast.unparse(node.test)
            elif isinstance(node, ast.Match):
                kind, expression = "match", ast.unparse(node)
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                kind = "dynamic-iteration"
                expression = f"{ast.unparse(node.target)} in {ast.unparse(node.iter)}"
            elif isinstance(node, ast.Call) and (
                call_name(node).split(".")[-1] in {"Workflow", "Steps"}
                or call_name(node).endswith(".add")
            ):
                kind, expression = "composition-call", ast.unparse(node)
            elif isinstance(node, ast.Raise):
                kind, expression = "error", ast.unparse(node)
            elif isinstance(node, ast.Dict) and any(
                isinstance(v, ast.Name) and v.id.startswith("build_")
                for v in node.values
            ):
                kind, expression = "builder-table", ast.unparse(node)
            else:
                continue
            branches.append(
                {
                    "source": relative,
                    "line": node.lineno,
                    "kind": kind,
                    "expression": expression,
                }
            )
    ci = {}
    for folder in (".github/workflows", ".github/actions"):
        for path in sorted((root / folder).rglob("*.y*ml")):
            # BaseLoader preserves GitHub's `on` key instead of YAML 1.1 bools.
            ci[path.relative_to(root).as_posix()] = yaml.load(
                path.read_text(), Loader=yaml.BaseLoader
            )
    project = root / "packages/nanolab/pyproject.toml"
    scripts = tomllib.loads(project.read_text())["project"].get("scripts", {})
    return {
        "modules": modules,
        "cli": commands,
        "python": python_entries,
        "branches": branches,
        "ci": ci,
        "console_scripts": scripts,
        "import_boundary": import_boundary,
    }


def assert_reviewed(actual: dict, expected: dict) -> None:
    """Fail closed when a workflow/dispatch surface changes, including CI."""
    for key in ("modules", "cli", "python", "ci", "console_scripts"):
        if actual[key] != expected[key]:
            if isinstance(actual[key], dict):
                changed = sorted(
                    k
                    for k in actual[key].keys() | expected[key].keys()
                    if actual[key].get(k) != expected[key].get(k)
                )
            else:
                changed = [key]
            raise AssertionError(
                f"Unreviewed dispatch/workflow inventory ({key}): {changed}. "
                "Review traceability gaps; regeneration is not verification."
            )


def validate_spec(root: Path, spec: dict, surfaces: dict) -> None:
    """Require concrete source/test references and account for every CLI path."""
    covered = set()
    identifiers = []
    for contract in spec["contracts"]:
        identifiers.append(contract["id"])
        covered.update(contract.get("cli", []))
        for key in ("sources", "tests"):
            if not contract[key]:
                raise ValueError(f"Missing {key}: {contract['id']}")
            for reference in contract[key]:
                if not (root / reference).is_file():
                    raise ValueError(f"Missing {key} reference: {reference}")
        if (
            not contract["outputs"]
            or not contract["success"]
            or not contract["resources"]
        ):
            raise ValueError(f"Incomplete obligation: {contract['id']}")
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Duplicate contract IDs")
    if covered != set(surfaces["cli"]):
        raise ValueError(f"CLI mapping gap: {sorted(covered ^ set(surfaces['cli']))}")


def obligation(contract: dict, level: str) -> dict:
    """Separate offline obligations from explicitly scoped E2E exemptions."""
    family = contract.get("workflow")
    exempt = None
    if level == "e2e":
        if family and family.startswith("one-shot-"):
            exempt = "EXEMPT-ONE-SHOT"
        elif family == "soak":
            exempt = "EXEMPT-SOAK"
    status = exempt or "BLOCKED"
    reason = (
        "E2E exemption only; unit, plan and offline contracts remain mandatory"
        if exempt
        else "Not executed or paired with identity evidence by this sidecar"
    )
    implementations = (
        ("java", "rust") if level == "e2e" else ("implementation-neutral",)
    )
    results = {
        phase: {
            impl: {"status": status, "evidence": [], "reason": reason}
            for impl in implementations
        }
        for phase in ("baseline", "candidate")
    }
    if family == "heap-analysis" and level == "e2e":
        for phase in results.values():
            phase["rust"]["reason"] = (
                "BLOCKED: Rust heap capability/equivalence not established; "
                "diagnostic rejection is not successful heap E2E"
            )
    return {
        **contract,
        "id": f"{contract['id']}:{level}",
        "level": level,
        "mandatory": exempt is None,
        "results": results,
        "test_mapping": "related files; not execution or branch coverage proof",
        "implementation_scope": "E2E obligations; Rust support unproven",
    }


def discovery_rows(inventory: dict, plans: list[dict]) -> list[dict]:
    """Preserve actual preset/provider observations, never a Cartesian product."""
    result = []
    seen = set()
    for number, plan in enumerate(plans, 1):
        scenario = inventory["scenarios"].get(plan["scenario"])
        key = (plan["scenario"], plan["provider"])
        if key in seen:
            raise ValueError(f"Duplicate discovery key: {key}")
        seen.add(key)
        if scenario is None or plan["provider"] not in scenario["providers"]:
            raise ValueError(f"Discovery outside recorded provider policy: {key}")
        result.append(
            {
                "id": f"discovery:{key[0]}:{key[1]}",
                "mandatory": False,
                "classification": (
                    "discovery only; provider eligibility is not capability proof"
                ),
                "source": f"{EVIDENCE}/baseline-plans.jsonl:{number}",
                "scenario": key[0],
                "provider": key[1],
                "workflow": plan["workflow"],
                "backend": plan["backend"],
                "recipe": plan["recipe"],
                "entry": scenario["entry"],
                "plan_status": plan["plan_status"],
                "diagnostic": plan.get("diagnostic"),
                "access": "source planning; external provider differs from HTTP access",
                "tasks": plan.get("tasks", []),
                "e2e_status": "BLOCKED",
                "e2e_evidence": [],
            }
        )
    return sorted(result, key=lambda row: row["id"])


def reviewed_candidate(root: Path, surfaces: dict) -> tuple[dict, dict]:
    """Require the exact reviewed delta; never exclude changed modules from guards."""
    review = read_json(root / EVIDENCE / "traceability-candidate-review.json")
    previous_path = root / review["previous_snapshot"]
    if digest(read_artifact(previous_path)) != review["previous_snapshot_sha256"]:
        raise ValueError("Historical candidate snapshot changed")
    previous = read_json(previous_path)
    before = previous["surfaces"]["modules"]
    after = surfaces["modules"]
    delta = {
        path: {"before": before.get(path), "after": after.get(path)}
        for path in sorted(before.keys() | after.keys())
        if before.get(path) != after.get(path)
    }
    expected = {
        path: {"before": row["before"], "after": row["after"]}
        for path, row in review["module_delta"].items()
    }
    if delta != expected:
        raise ValueError("Candidate differs from the exact reviewed module delta")
    for key, fingerprints in review["surface_digests"].items():
        if (
            digest(encoded(previous["surfaces"][key])) != fingerprints["before"]
            or digest(encoded(surfaces[key])) != fingerprints["after"]
        ):
            raise ValueError(f"Candidate differs from reviewed entrypoint delta: {key}")
    for path, expected_hash in review["evidence_sha256"].items():
        if digest(read_artifact(root / path)) != expected_hash:
            raise ValueError(f"Reviewed characterization evidence changed: {path}")
    for name in ("baseline-inventory.json", "baseline-plans.jsonl"):
        if (
            digest(read_artifact(root / EVIDENCE / name))
            != previous["provenance"]["input_sha256"][name]
        ):
            raise ValueError(f"Archived baseline input changed: {name}")
    return review, previous


def build_report(root: Path, archive: Path) -> dict:
    """Build deterministic retrospective evidence from the supplied local archive."""
    evidence = root / EVIDENCE
    inventory = read_json(evidence / "baseline-inventory.json")
    plans = [
        json.loads(line)
        for line in read_artifact(evidence / "baseline-plans.jsonl").splitlines()
        if line.strip()
    ]
    spec = read_json(evidence / "traceability-spec.json")
    surfaces = discover(root)
    baseline = discover(archive, historical=True)
    review, previous = reviewed_candidate(root, surfaces)
    if (
        baseline["modules"] != previous["provenance"]["baseline_modules"]
        or digest(encoded(baseline))
        != previous["provenance"]["baseline_surface_sha256"]
    ):
        raise ValueError(
            "Archived baseline surfaces changed; refusing candidate refresh"
        )
    validate_spec(root, spec, surfaces)
    if set(surfaces["cli"]) != set(inventory["commands"]):
        raise ValueError("Actual AST CLI registrations differ from baseline inventory")
    matrix = [
        obligation(contract, level)
        for contract in spec["contracts"]
        for level in contract["levels"]
    ]
    discoveries = discovery_rows(inventory, plans)
    for row in matrix:
        row["discovery_refs"] = [
            d["id"] for d in discoveries if d["workflow"] == row.get("workflow")
        ]
        eligible = [
            d
            for d in discoveries
            if d["id"] in row["discovery_refs"] and d["plan_status"] == "PASS"
        ]
        if row["id"].startswith("runtime-comparison:"):
            eligible = [
                d
                for d in eligible
                if inventory["scenarios"][d["scenario"]]["input"].get("loadProfile")
                in {"comparison", "mixed", "experiment-01"}
            ]
        eligible.sort(key=lambda d: (d["provider"] != "local", d["id"]))
        row["representative_discovery"] = eligible[0]["id"] if eligible else None
        row["representative_limit"] = (
            "One existing compiled planning example only; not a runnable pair or "
            "coverage of all discovery_refs. None means input binding is still a gap."
        )
    mapped_sources = {source for c in spec["contracts"] for source in c["sources"]}
    # Extend candidate evidence without changing the historical discovery scope
    # or the frozen archived surface fingerprint.
    inputs_path = SOURCE / "application/inputs.py"
    boundary_edges = surfaces["import_boundary"] + experiment_imports(
        ast.parse((root / inputs_path).read_text()), inputs_path.as_posix()
    )
    common_sources = {
        (SOURCE / path).as_posix()
        for path in (
            "application/inputs.py",
            "plans/dispatch.py",
            "runner/__init__.py",
            "runner/soak.py",
        )
    }
    boundary = review["characterizations"]["common_import_boundary"]
    forbidden = tuple(boundary["forbidden_prefixes"])
    return {
        "schema_version": 1,
        "guard_scope": {
            "candidate_version": 2,
            "archive_projection_version": 1,
            "explicit_candidate_additions": sorted(SAMPLER_SURFACES),
            "limit": (
                "Sampler files lacked prior candidate hashes; current exact hashes "
                "are new guard coverage, not reconstructed pre-change evidence."
            ),
        },
        "provenance": {
            "baseline_revision_asserted_by_operator": INITIAL,
            "baseline_kind": "retrospective code archive; not frozen before changes",
            "archive_identity_limit": (
                "Content hash only; archive commit identity is operator-supplied"
            ),
            "baseline_modules": baseline["modules"],
            "baseline_surface_sha256": digest(encoded(baseline)),
            "input_sha256": {
                name: digest(read_artifact(evidence / name))
                for name in (
                    "baseline-inventory.json",
                    "baseline-plans.jsonl",
                    "traceability-spec.json",
                    "traceability-candidate-review.json",
                )
            },
            "changed_surface_modules": sorted(
                p
                for p in surfaces["modules"].keys() | baseline["modules"].keys()
                if surfaces["modules"].get(p) != baseline["modules"].get(p)
            ),
        },
        "counts": {
            "presets": len(inventory["scenarios"]),
            "recipes": len(inventory["recipes"]),
            "cli_paths": len(surfaces["cli"]),
            "discovery_rows": len(discoveries),
            "discovery_plan_status": dict(
                Counter(d["plan_status"] for d in discoveries)
            ),
            "matrix_obligations": len(matrix),
            "mandatory_obligations": sum(r["mandatory"] for r in matrix),
            "executed_e2e_pairs": 0,
            "conforming_e2e_pairs": 0,
        },
        "policy": {
            "discovery_is_mandatory": False,
            "exemptions": "one-shot and soak E2E only",
            "offline": (
                "Parsing, mocked contracts and report recomputation differ from E2E"
            ),
            "status": "No PASS from pilot/suite logs without row-specific evidence",
            "coverage": "Bounded map; unlinked branches/dynamic expansions remain gaps",
        },
        "common_runner_boundary": {
            "verification_status": "BLOCKED",
            "finding": (
                "Selected common-operation import guard passes; full plan execution "
                "and broader common-operation isolation remain unverified"
            ),
            "candidate_characterization": boundary,
            "shared_api": ["nanolab.runner.check_run", "nanolab.runner.run_and_record"],
            "reuse": "CLI imports these functions; TUI calls them through runner",
            "direct_imports": boundary_edges,
            "eager_execution_blockers": [
                edge
                for edge in boundary_edges
                if edge["source"] in common_sources
                and edge["eager_execution_dependency"]
                and edge["module"].startswith(forbidden)
            ],
            "other_eager_dependency_edges": [
                edge
                for edge in boundary_edges
                if edge["eager_execution_dependency"]
                and not (
                    edge["source"] in common_sources
                    and edge["module"].startswith(forbidden)
                )
            ],
            "limits": (
                "Config imports are allowed. Dispatch characterization imports the "
                "builder only; it does not compile or execute a plan. Remaining "
                "CLI/experiment-specific eager edges are not common-root blockers."
            ),
        },
        "reviewed_candidate_delta": review,
        # Conditions are retained once below, with their file-level associations.
        "surfaces": {
            key: value for key, value in surfaces.items() if key != "branches"
        },
        "matrix": matrix,
        "discovery": discoveries,
        "gaps": spec["gaps"],
        "unmapped_surface_modules": sorted(set(surfaces["modules"]) - mapped_sources),
        "branch_traceability": [
            {
                **branch,
                "contracts": [
                    c["id"]
                    for c in spec["contracts"]
                    if branch["source"] in c["sources"]
                ],
                "coverage_status": (
                    "GAP: file association only; branch execution unproven"
                ),
            }
            for branch in surfaces["branches"]
        ],
    }


def main() -> None:
    """Generate authorized sidecars or check inventory without running workflows."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--archive", type=Path, default=ARCHIVE)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--write", action="store_true")
    action.add_argument("--check", action="store_true")
    args = parser.parse_args()
    target = args.root / EVIDENCE / "traceability.json"
    if args.check:
        report = read_json(target)
        actual = discover(args.root)
        assert_reviewed(actual, report["surfaces"])
        _, previous = reviewed_candidate(args.root, actual)
        for key in ("baseline_modules", "baseline_surface_sha256"):
            if report["provenance"][key] != previous["provenance"][key]:
                raise ValueError(f"Archived baseline provenance changed: {key}")
        validate_spec(
            args.root,
            read_json(args.root / EVIDENCE / "traceability-spec.json"),
            actual,
        )
        for name, expected in report["provenance"]["input_sha256"].items():
            if digest(read_artifact(args.root / EVIDENCE / name)) != expected:
                raise ValueError(f"Changed traceability input: {name}")
        print("Reviewed dispatch inventory matches; this is not E2E verification")
    else:
        report = build_report(args.root, args.archive)
        write_artifact(target, encoded(report))
        matrix = args.root / EVIDENCE / "traceability-matrix.jsonl"
        write_artifact(
            matrix,
            "".join(json.dumps(row, sort_keys=True) + "\n" for row in report["matrix"]),
        )
        print(encoded(report["counts"]), end="")


if __name__ == "__main__":
    main()
