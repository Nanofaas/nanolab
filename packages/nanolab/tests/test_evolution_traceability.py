"""Bounded sidecar guards: source discovery is never execution evidence."""

import ast
import copy
import gzip
import hashlib
import json
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE = ROOT / "docs/testing/evolution-20261223"
SIDECAR = runpy.run_path(str(ROOT / "scripts/evolution-traceability.py"))


@pytest.fixture(scope="module")
def report():
    return SIDECAR["read_json"](EVIDENCE / "traceability.json")


@pytest.fixture
def source_fixture(tmp_path):
    """Use a tiny NanoLab tree; never inspect an external product checkout."""
    package = tmp_path / "packages/nanolab"
    source = package / "src/nanolab"
    (source / "plans").mkdir(parents=True)
    (source / "plans/dispatch.py").write_text(
        "def dispatch(name):\n"
        "    if name == 'validate':\n"
        "        return build_validate_plan()\n"
        "    raise ValueError(name)\n"
    )
    (package / "pyproject.toml").write_text(
        '[project.scripts]\nnanolab = "nanolab.app.main:main"\n'
    )
    ci = tmp_path / ".github/workflows"
    ci.mkdir(parents=True)
    (ci / "ci.yml").write_text("on: push\njobs: {}\n")
    # A parser error here would reveal accidental external-product scanning.
    (tmp_path / "nanofaas").mkdir()
    (tmp_path / "nanofaas/do_not_inspect.py").write_text("not valid python !")
    return tmp_path


def test_current_dispatch_and_workflows_match_reviewed_sidecar(report):
    SIDECAR["assert_reviewed"](SIDECAR["discover"](ROOT), report["surfaces"])


@pytest.mark.parametrize("mutation", ["dispatch", "new-module", "ci", "cli"])
def test_negative_uninventoried_dispatch_or_workflow(source_fixture, mutation):
    discover = SIDECAR["discover"]
    expected = discover(source_fixture)
    source = source_fixture / "packages/nanolab/src/nanolab"
    if mutation == "dispatch":
        path = source / "plans/dispatch.py"
        path.write_text(
            path.read_text().replace(
                "    raise ValueError(name)",
                "    if name == 'new-workflow':\n"
                "        return build_new_plan()\n"
                "    raise ValueError(name)",
            )
        )
    elif mutation == "new-module":
        # Outside the fixed dispatch folders, detected by Workflow construction.
        (source / "new_runtime.py").write_text(
            "def new_workflow():\n    return Workflow('unlisted')\n"
        )
    elif mutation == "ci":
        (source_fixture / ".github/workflows/unlisted.yml").write_text(
            "on: push\njobs:\n  new:\n    steps:\n      - run: nanolab run new.yaml\n"
        )
    else:
        (source / "new_cli.py").write_text(
            "@app.command('unlisted')\ndef new_command():\n    pass\n"
        )
    with pytest.raises(AssertionError, match="Unreviewed dispatch/workflow"):
        SIDECAR["assert_reviewed"](discover(source_fixture), expected)


def test_guard_ignores_comments_but_preserves_github_on(source_fixture):
    discover = SIDECAR["discover"]
    before = discover(source_fixture)
    path = source_fixture / "packages/nanolab/src/nanolab/plans/dispatch.py"
    path.write_text("# a review note\n" + path.read_text())
    after = discover(source_fixture)
    SIDECAR["assert_reviewed"](after, before)
    assert after["ci"][".github/workflows/ci.yml"]["on"] == "push"


def test_all_cli_paths_have_concrete_existing_test_and_source_links(report):
    spec = SIDECAR["read_json"](EVIDENCE / "traceability-spec.json")
    SIDECAR["validate_spec"](ROOT, spec, report["surfaces"])
    baseline = SIDECAR["read_json"](EVIDENCE / "baseline-inventory.json")
    assert set(report["surfaces"]["cli"]) == set(baseline["commands"])
    # Removing a contract cannot silently turn a reachable command into coverage.
    spec["contracts"] = [c for c in spec["contracts"] if c["id"] != "doctor"]
    with pytest.raises(ValueError, match="CLI mapping gap"):
        SIDECAR["validate_spec"](ROOT, spec, report["surfaces"])


def test_discovery_is_not_mandatory_or_runtime_success(report):
    assert report["counts"]["discovery_rows"] == 307
    assert report["counts"]["presets"] == 110
    assert report["counts"]["recipes"] == 48
    assert report["counts"]["cli_paths"] == 19
    for row in report["discovery"]:
        assert row["mandatory"] is False
        assert row["e2e_status"] == "BLOCKED"
        assert not row["e2e_evidence"]
    assert report["counts"]["executed_e2e_pairs"] == 0
    assert report["counts"]["conforming_e2e_pairs"] == 0


def test_unexecuted_mandatory_and_heap_rust_stay_blocked(report):
    for row in report["matrix"]:
        for phase in row["results"].values():
            for result in phase.values():
                assert result["evidence"] == []
                if row["mandatory"]:
                    assert result["status"] == "BLOCKED"
                else:
                    assert row["level"] == "e2e"
                    assert result["status"] in {"EXEMPT-ONE-SHOT", "EXEMPT-SOAK"}
    heap = next(r for r in report["matrix"] if r["id"] == "workflow-heap-analysis:e2e")
    assert heap["mandatory"]
    for phase in heap["results"].values():
        assert phase["rust"]["status"] == "BLOCKED"
        assert "diagnostic rejection" in phase["rust"]["reason"]


@pytest.mark.parametrize("workflow", ["soak", "one-shot-experiment"])
def test_exemption_cannot_leak_to_unit_plan_or_offline(workflow):
    contract = {"id": "fixture", "workflow": workflow}
    for level in ("unit-plan", "offline", "definition-contract"):
        row = SIDECAR["obligation"](contract, level)
        assert row["mandatory"]
        assert (
            row["results"]["candidate"]["implementation-neutral"]["status"] == "BLOCKED"
        )
    assert not SIDECAR["obligation"](contract, "e2e")["mandatory"]


def test_unsupported_provider_is_not_synthesized(report):
    inventory = {
        "scenarios": {"example.yaml": {"providers": ["local"], "entry": "cli"}}
    }
    plan = copy.deepcopy(report["discovery"][0])
    plan.update(scenario="example.yaml", provider="azure")
    with pytest.raises(ValueError, match="outside recorded provider policy"):
        SIDECAR["discovery_rows"](inventory, [plan])


def test_sidecar_inputs_and_jsonl_are_consistent(report):
    for name, expected in report["provenance"]["input_sha256"].items():
        assert SIDECAR["digest"](SIDECAR["read_artifact"](EVIDENCE / name)) == expected
    rows = [
        json.loads(line)
        for line in SIDECAR["read_artifact"](
            EVIDENCE / "traceability-matrix.jsonl"
        ).splitlines()
    ]
    assert rows == report["matrix"]
    assert len({row["id"] for row in rows}) == len(rows)
    discovery = {row["id"]: row for row in report["discovery"]}
    for row in rows:
        representative = row["representative_discovery"]
        if representative is not None:
            assert representative in row["discovery_refs"]
            assert discovery[representative]["plan_status"] == "PASS"
    assert "retrospective" in report["provenance"]["baseline_kind"]
    assert report["gaps"] and report["unmapped_surface_modules"]
    assert all(
        row["coverage_status"].startswith("GAP:")
        for row in report["branch_traceability"]
    )


def test_discovery_is_deterministic_without_product_imports(source_fixture):
    discover = SIDECAR["discover"]
    assert SIDECAR["encoded"](discover(source_fixture)) == SIDECAR["encoded"](
        discover(source_fixture)
    )


def test_boundary_distinguishes_models_eager_execution_and_deferred_imports():
    tree = ast.parse(
        "from nanolab.config.soak import SoakConfig\n"
        "from nanolab.tasks.soak.workflow import finalize_soak_terminal\n"
        "def heap():\n"
        "    from nanolab.plans.heap_analysis import build_heap_analysis_plan\n"
    )
    model, execution, deferred = SIDECAR["experiment_imports"](tree, "fixture.py")
    assert model["classification"] == "declarative-config-or-helper"
    assert not model["eager_execution_dependency"]
    assert execution["eager_execution_dependency"]
    assert deferred["scope"] == "function-local"
    assert not deferred["eager_execution_dependency"]


def test_report_records_scoped_common_import_evidence_and_existing_reuse(report):
    boundary = report["common_runner_boundary"]
    assert boundary["verification_status"] == "BLOCKED"
    assert boundary["candidate_characterization"]["candidate_status"] == "PASS"
    assert not boundary["eager_execution_blockers"]
    assert boundary["other_eager_dependency_edges"]
    source = "packages/nanolab/src/nanolab/"
    deferred = {
        (r["source"], r["module"])
        for r in boundary["direct_imports"]
        if r["scope"] == "function-local"
    }
    assert (source + "runner/__init__.py", "nanolab.plans.soak") in deferred
    assert (source + "runner/__init__.py", "nanolab.tasks.soak.workflow") in deferred
    assert (source + "plans/dispatch.py", "nanolab.one_shot.infrastructure") in deferred
    assert (
        source + "application/inputs.py",
        "nanolab.tasks.soak.artifacts",
    ) in deferred
    status_edge = next(
        r
        for r in boundary["direct_imports"]
        if r["source"] == source + "runner/soak.py"
    )
    assert status_edge["guards"] == ["TYPE_CHECKING"]
    assert not status_edge["eager_execution_dependency"]
    for path, names in (
        ("cli/product.py", {"check_run", "run_and_record"}),
        ("tui/app.py", {"runner.check_run", "runner.run_and_record"}),
    ):
        tree = ast.parse((ROOT / source / path).read_text())
        calls = {
            ast.unparse(node.func)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
        }
        assert names <= calls


def test_reviewed_final_delta_preserves_baseline_and_prior_reviews(report):
    review, previous = SIDECAR["reviewed_candidate"](ROOT, report["surfaces"])
    assert review == report["reviewed_candidate_delta"]
    assert review["previous_review_id"] == previous["reviewed_candidate_delta"]["id"]
    assert set(review["module_delta"]) == {
        "packages/nanolab/src/nanolab/" + path
        for path in (
            "tasks/loadtest/sampling.py",
            "tasks/loadtest/autoscaling.py",
            "plans/contract.py",
            "plans/loadtest.py",
            "tasks/loadtest/__init__.py",
            "tasks/soak/builds.py",
            "tasks/soak/images.py",
            "tasks/soak/preparation.py",
            "workspace/recipe.py",
        )
    }
    cursor = report
    seen = set()
    while "reviewed_candidate_delta" in cursor:
        history = cursor["reviewed_candidate_delta"]
        path = ROOT / history["previous_snapshot"]
        assert path not in seen
        seen.add(path)
        assert (
            SIDECAR["digest"](SIDECAR["read_artifact"](path))
            == history["previous_snapshot_sha256"]
        )
        cursor = SIDECAR["read_json"](path)
        for key in ("baseline_modules", "baseline_surface_sha256"):
            assert report["provenance"][key] == cursor["provenance"][key]
        for name in ("baseline-inventory.json", "baseline-plans.jsonl"):
            assert (
                report["provenance"]["input_sha256"][name]
                == cursor["provenance"]["input_sha256"][name]
            )
    for name in SIDECAR["SAMPLER_SURFACES"]:
        assert (
            previous["reviewed_candidate_delta"]["module_delta"][
                "packages/nanolab/src/nanolab/" + name
            ]["before"]
            is None
        )
    for path, delta in review["module_delta"].items():
        assert delta["before"] == previous["surfaces"]["modules"][path]
        assert delta["after"] == report["surfaces"]["modules"][path]
    assert (
        review["characterizations"]["sampling_import_boundary"]["candidate_status"]
        == "PASS"
    )
    assert review["characterizations"]["tui_runtime_plan"]["candidate_status"] == "PASS"
    assert review["characterizations"]["sampler_startup"]["candidate_status"] == "PASS"
    assert all(
        row["before"] == row["after"] for row in review["surface_digests"].values()
    )


@pytest.mark.parametrize(
    "name", ["sampling", "concurrency", "resources", "autoscaling"]
)
def test_explicit_sampler_guard_detects_changes_outside_dispatch(source_fixture, name):
    path = (
        source_fixture / "packages/nanolab/src/nanolab/tasks/loadtest" / (name + ".py")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("def sample():\n    return 1\n")
    discover = SIDECAR["discover"]
    before = discover(source_fixture)
    key = path.relative_to(source_fixture).as_posix()
    assert key in before["modules"]
    assert key not in discover(source_fixture, historical=True)["modules"]
    path.write_text("def sample():\n    raise RuntimeError('unreviewed')\n")
    with pytest.raises(AssertionError, match="Unreviewed dispatch/workflow"):
        SIDECAR["assert_reviewed"](discover(source_fixture), before)


@pytest.mark.parametrize(
    "module",
    [
        "plans/dispatch.py",
        "tui/workflow.py",
        "tasks/loadtest/sampling.py",
        "tasks/loadtest/concurrency.py",
        "tasks/loadtest/resources.py",
        "tasks/loadtest/autoscaling.py",
    ],
)
def test_reviewed_delta_does_not_authorize_another_hash_change(report, module):
    altered = copy.deepcopy(report["surfaces"])
    altered["modules"]["packages/nanolab/src/nanolab/" + module] = "unreviewed"
    with pytest.raises(ValueError, match="exact reviewed module delta"):
        SIDECAR["reviewed_candidate"](ROOT, altered)


@pytest.mark.parametrize("suffix", [".json", ".jsonl"])
def test_gzip_fallback_preserves_uncompressed_bytes_and_hash(tmp_path, suffix):
    path = tmp_path / ("evidence" + suffix)
    payload = '{"label":"λ :warning:"}\r\n'
    expected = SIDECAR["digest"](payload)
    packed = Path(str(path) + ".gz")
    packed.write_bytes(gzip.compress(payload.encode(), mtime=0))
    assert SIDECAR["read_artifact"](path) == payload
    assert SIDECAR["digest"](SIDECAR["read_artifact"](path)) == expected
    SIDECAR["write_artifact"](path, payload)
    assert not path.exists()
    first = packed.read_bytes()
    SIDECAR["write_artifact"](path, payload)
    assert packed.read_bytes() == first
    assert gzip.decompress(first) == payload.encode()


def test_gzip_corruption_is_not_accepted(tmp_path):
    path = tmp_path / "bad.json"
    Path(str(path) + ".gz").write_bytes(b"not gzip")
    with pytest.raises(gzip.BadGzipFile):
        SIDECAR["read_artifact"](path)


def test_plain_artifact_takes_precedence_over_fallback(tmp_path):
    path = tmp_path / "evidence.json"
    path.write_text('{"current":true}')
    Path(str(path) + ".gz").write_bytes(gzip.compress(b"stale", mtime=0))
    assert SIDECAR["read_json"](path) == {"current": True}


def test_lossless_storage_preserves_original_snapshot_bytes():
    receipt = SIDECAR["read_json"](EVIDENCE / "traceability-lossless-storage.json")
    for row in receipt["files"]:
        packed = (ROOT / row["stored_path"]).read_bytes()
        raw = gzip.decompress(packed)
        assert hashlib.sha256(raw).hexdigest() == row["uncompressed_sha256"]
        assert hashlib.sha256(packed).hexdigest() == row["compressed_sha256"]
        assert len(raw) == row["uncompressed_bytes"]
        assert len(packed) == row["compressed_bytes"]
        assert len(packed) <= 1024 * 1024
        assert SIDECAR["read_artifact"](ROOT / row["logical_path"]).encode() == raw
