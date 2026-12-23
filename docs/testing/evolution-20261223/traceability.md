# Bounded evolutionary traceability sidecar

## Current v3 delayed-bootstrap gate review

The reviewed production bytes match the coordinator's frozen sampling.py SHA-256
`f9db7544b7229be466aa70bd8cf07728399f0a6e2fa7ea9ac402a4e3a680a4f3`;
the lifecycle test SHA is
`e5c3428155d05a63b4fc1ba6ac0dcfebece8b135d94110aad788108a3fbd194e`.
The per-launch admission event/decision prevents a failed unpublished native
worker from entering its target, including after an immediate restart clears the
shared stop event. An unpublished worker may briefly outlive cancellation; this
is a target-access guarantee, not synchronous termination of every native launch.

The immediate v2 predecessor is frozen byte-for-byte in
[traceability-pre-delayed-bootstrap.json.gz](traceability-pre-delayed-bootstrap.json.gz),
uncompressed SHA `3cf78448da2fdb6b1aa8ede63c8d42b3f4ef47300ab7a2f5f689d3002c74d4d0`.
Its one-file delta (`sampling.py`) is recorded explicitly. The existing cumulative
guard remains the exact two-file delta from the pre-cycle checkpoint, preserving
its guard tests without edits. The immediate predecessor is additionally bound
as checked evidence; no blanket exception or source/test edit was introduced.

Supplied evidence records **4 red delayed-bootstrap cases**, then **138 component
tests passed** and package types **0 errors/warnings/notes**. The four variants cover
KeyboardInterrupt/RuntimeError with and without immediate restart, target access
and eventual worker teardown. A concurrent evidence-only addition to the import
boundary test was also reviewed: its original two-test prefix reproduces the old
SHA exactly; the added negative graph fixture checks new cycles without hiding
existing cycles. All **3 import-boundary tests** independently passed. That test
and the graph-comparison tool now have explicit evidence hashes.

See [v3 guard tests](traceability-v3-guard-tests.log) and
[validation](traceability-v3-validation.log). Prior full-suite, metrics, installed
wheel, CLI and pilot results remain evidence of their earlier checkpoints.
Final full pure/build/metrics reruns are still required. Runtime matrix outcomes
and original archived baseline are unchanged. The sections below are historical.

## Previous v2 sampling import-cycle refresh

The exact reviewed delta is limited to `tasks/loadtest/sampling.py` and
`tasks/loadtest/autoscaling.py`. The existing `Sampling` protocol moved unchanged
into the shared primitive; autoscaling re-exports `Sampling as Sampling`, preserving
the old import API. Removing the reverse TYPE_CHECKING import eliminates the cycle
seen by default grimp analysis. Watcher/helper implementations are unchanged.

The preceding candidate is retained byte-for-byte in
[traceability-pre-sampling-import-cycle.json.gz](traceability-pre-sampling-import-cycle.json.gz),
with original uncompressed SHA-256
`4acc3c4419683987bfa9522f792c5cde2e0637c67e970f925afbabb14044ebd0`.
The original archived baseline and all earlier checkpoint hashes remain unchanged.
The review now permits exactly these two before/after hashes; no exclusions or
blanket refresh were added. The storage receipt preserves the old checkpoint entry
and records the newly generated compressed candidate separately.

Evidence: the supplied red log has **1 failed, 1 passed**; the supplied candidate
suite has **223 passed** (217 loadtest, 2 architecture, 4 common-boundary tests).
An independent focused run passed both default-grimp positive/negative tests
([log](traceability-sampling-import-tests.log)). `--write`, `--check`, Ruff and
**32 sidecar tests** pass ([guard log](traceability-sampling-cycle-guard-tests.log)),
including unknown hash/workflow fixtures and the full frozen snapshot chain.
Prior helper coverage remains historical evidence and is not relabeled as coverage
of the new source bytes.

Full pure CI, rebuilt installed wheels and metrics must be rerun for this candidate.
The existing CLI raw comparisons remain valid evidence of their **pre-cycle-fix
checkpoint**, not final-v2 source bytes; their raw artifacts and reports are unchanged.
No runtime outcomes were promoted. Matrix changes only add the import-boundary test
reference to the two loadtest obligations; statuses, counts and exemptions are unchanged.
No production, external product, infrastructure or remote writes were made.

Commands for this refresh:

```bash
env -u NANOFAAS_ROOT .venv/bin/pytest -c packages/nanolab/pyproject.toml \
  packages/nanolab/tests/test_sampling_import_boundary.py --no-cov -q
.venv/bin/python scripts/evolution-traceability.py --write
.venv/bin/python scripts/evolution-traceability.py --check
env -u NANOFAAS_ROOT .venv/bin/pytest -c packages/nanolab/pyproject.toml \
  packages/nanolab/tests/test_evolution_traceability.py --no-cov -q
.venv/bin/ruff check packages/nanolab/tests/test_evolution_traceability.py
```

The remaining sections describe earlier checkpoints and retain their historical
claims; this section supersedes their statements that source bytes are final.

## Previous callback/sampler checkpoint — superseded by import-cycle review

This section supersedes the earlier candidate stages retained below. Final
production code was read-only during this traceability refresh.

- **Exact review:** six changed existing modules (`runner/__init__.py` and
  `tui/{app,event_aggregator,workflow,workflow_controller,presentation}.py`), plus
  four newly guarded sampler files (`tasks/loadtest/{sampling,concurrency,
  resources,autoscaling}.py`). The prior sampling guard gap is closed without
  inventing historical candidate hashes. The original archive projection and
  baseline hashes remain unchanged; all prior review snapshots are retained.
- **Actual-plan callback:** publishes the actual selected runtime TaskDefinitions
  before task execution. Future/unexecuted tasks remain visible; UUID identity,
  prior provisioning events/logs, selection and callback-error cleanup are tested.
  The controller does not mark a second pending task failed after the engine has
  identified the actual failure. This supersedes the provisional event-only UI.
- **Title normalization:** only the observed lowercase prerequisite/toolchain
  prefixes gain centralized imperative wording; raw task IDs and stored titles
  remain unchanged. Literal Rich Text behavior remains intact.
- **Sampler ownership:** the shared start helper compensates interruption before
  or after actual thread launch for concurrency/resource/replica watchers and
  preserves primary failures if cleanup reports another error.
- **Independent checks:** 181 TUI tests, 217 sampler tests and **32 final sidecar
  tests passed**. `--check` and Ruff pass. Supplied helper-only coverage is
  **64/64 statements and 18/18 branches**, saved in
  [traceability-sampler-coverage.json](traceability-sampler-coverage.json).
  The sampler source and evidence still match that independent review receipt.
- **Storage:** all four large traceability snapshots are deterministically gzipped
  after exact byte-for-byte round-trip verification, with a separate
  [traceability-lossless-storage.json](traceability-lossless-storage.json) receipt.
  `read_artifact` prefers a plain logical path and otherwise reads its `.gz`
  sibling. All existing hashes identify the original uncompressed bytes.
  `--write` preserves gzip storage rather than recreating large plain files.
  The largest stored snapshot is 231,341 bytes, below the 1,024 KB hook limit.
  No exemptions or metric thresholds changed. Other compressed baseline/raw
  evidence and its receipts remain coordinator-owned.
- **Parity:** matrix runtime results are unchanged. The HTTP comparison tool and
  separate pilot ledger are not folded into the matrix. No E2E pair is promoted
  based on step outcomes, tests, or matching invocation samples.

The snapshot and guard are ready for full pure CI. The latest storage-aware
`--check` and 32 focused tests passed after the coordinator's raw-evidence storage
update. Only this narrative and the validation log were completed after the
readiness notification; no code, tests or hashed review inputs changed.

Current artifacts: [candidate](traceability.json.gz),
[exact review](traceability-candidate-review.json),
[final guard log](traceability-tests.log),
[validation log](traceability-validation.log),
[TUI log](traceability-tui-gzip-tests.log),
[sampler log](traceability-sampler-final-tests.log).

## Retained earlier review stages

The material below documents prior candidate stages; current counts and final
design/evidence are stated above. Logical `.json` paths in historical metadata
remain unchanged and resolve through the gzip fallback.


This is a **retrospective** map of the supplied NanoLab code archive
`/tmp/nanolab-evolution-baseline-code`, identified by the operator as
`07cf32ad8fe8c041ce09e4750190c4aac4473b4e`, and the current candidate tree.
It does not establish that an inventory was frozen before production changes.
Archive module hashes record content; they do not authenticate the supplied Git
revision. The pre-existing protocol's stronger freeze statement is not adopted
by this sidecar and was not edited.

Only new `scripts/evolution-traceability.py`, this directory's `traceability*`
files, and `packages/nanolab/tests/test_evolution_traceability.py` were written.
No product code, baseline inventory, inventory scripts, NanoFaaS files, or CI
configuration were changed. No network, infrastructure, Docker, push, or full
suite was run. Existing concurrent pilot results were not reclassified. The candidate refresh modifies only the sidecar script/test and `traceability*` artifacts; all reviewed product changes belong to separate corrections and were read-only during sidecar maintenance.

## Artifacts and interpretation

- [traceability-spec.json](traceability-spec.json): 36 reviewed contract groups
  linking concrete NanoLab source files and existing test files to selectors,
  outputs, resources, access modes, and success criteria. File associations are
  relevant test locations, **not branch coverage or execution proof**.
- [traceability.json](traceability.json.gz): normalized AST inventory, CLI/Python/CI
  surfaces, baseline/candidate module differences, input hashes, discovery rows,
  import-boundary findings, obligations, and explicit gaps.
- [traceability-matrix.jsonl](traceability-matrix.jsonl): the same 55 obligations
  as independently consumable deterministic JSONL rows. Each has baseline and
  candidate results; E2E rows separate Java and Rust.
- [traceability-tests.log](traceability-tests.log): 19 focused guard tests passed.
- [traceability-validation.log](traceability-validation.log): two independent
  regenerations matched the saved report byte-for-byte; reviewed inventory check
  passed. These checks do not execute any mapped product obligation.

The original inventory contains **110 scenario presets, 48 recipes, 19 CLI paths**
(including command groups). All 19 CLI registrations are located syntactically
in current NanoLab source and linked to contracts. TUI routing, explicit Python
exports/module entry guards/workflow constructors, and local CI workflow/action
content are inventoried too. Python candidates are not all public API promises.

The **307 discovery rows** are retained individually with source JSONL line,
provider, entry, plan diagnostic, and recorded task IDs/types/dependencies/resource
references. There are **228 successful plan captures and 79 blocked captures**.
None becomes a mandatory row automatically. They are not a full matrix of access
modes, dynamic branches, options, or implementation capabilities. No unsupported
Cartesian product is generated. A matrix row's `representative_discovery`, when
present, selects one actual successful planning example, not an E2E execution or
proof of support for both implementations. Missing representatives remain input
binding gaps; `discovery_refs` never means every referenced row is mandatory.

There are **51 mandatory obligations, all BLOCKED at the broader paired-verification level**, and four exemptions:
`EXEMPT-ONE-SHOT` for three one-shot E2E rows and `EXEMPT-SOAK` for soak E2E.
Exemptions do not apply to unit/plan checks, offline soak evaluation, report
recomputation, config validation, or CI contracts. Heap Rust remains BLOCKED:
its diagnostic rejection cannot complete a successful heap-analysis pair.
Executed and conforming E2E pair counts both remain zero in this sidecar.

## Access and dispatch findings

| Surface | Evidence and bounded obligation |
| --- | --- |
| CLI/TUI scenario execution | `cli/product.py`, `tui/app.py`, `plans/dispatch.py`: validation, selection/resume/cleanup and shared scenario dispatch; relevant command-surface, provider, resume and TUI tests are linked. |
| Runtime and dynamic selection | Builder tables, conditions, errors, loop inputs and composition calls are retained. Comparison/mixed/experiment-01, prepared comparisons, recipe/backend selection, module-cost arms, deferred heap and one-shot planning context have explicit contracts. |
| Source access | Source staging, input resolution and source compatibility are distinct from artifact consumption. Preset/provider policy admits shapes, not credentials, required roles, source capability or executable provenance. |
| Prebuilt distribution | `cli/product.py`, `plans/cli.py`, `plans/cli_distribution.py`: local container CLI branch, profile metadata, architecture/revision/component identity, Java/Rust selection. `--cli-distribution` and `--profile-root` require `--distribution`; unsupported shapes stay negative cases. |
| External access | Existing HTTP endpoint for local, non-recipe k8s CLI is distinct from the `external` SSH provider. Endpoint requirements and ownership must not be inferred from provider names. |
| Release | Generic `release.yaml` direct entry is retired. Current `release plan/run` use local profiles/distributions, with explicit build behavior; do not infer an Azure release E2E cell from the old discovery row. `release prepare` mutates historical source and is inventoried only; it was not run. |
| Offline operations | `list`, `workflows`, `inspect`, `doctor`, `calibrate analyze`, `compare-report`, and `soak-evaluate` have local parsing/inspection/report obligations separate from live execution. Generic planning may validate source inputs; it is not E2E. |
| CI | Workflow/action definitions retain actual job conditions, dependencies, matrices, shell commands and pins. Package smoke, plan generation, source contracts and live smoke have different effects. Definitions were read, not executed. |

## Reviewed candidate delta and characterization evidence

[traceability-pre-import-boundary.json](traceability-pre-import-boundary.json.gz)
preserves the previous candidate report byte-for-byte, including its original
blocker findings. It is a historical candidate snapshot, **not** a replacement
for the archived baseline.

[traceability-candidate-review.json](traceability-candidate-review.json) now records
exact before/after hashes for **one newly reviewed module**, `tui/workflow.py`.
[traceability-pre-tui-literal.json](traceability-pre-tui-literal.json.gz) preserves the
preceding candidate and its five-module import/quality review, including the
original reference to `traceability-pre-import-boundary.json`. The original
archive is unchanged. Current CLI/Python/CI/console surfaces are unchanged too.
Generation and `--check` validate the exact one-module delta and hashed evidence;
another module/hash/entrypoint change is rejected. No watched path or negative
fixture was removed and no hash exception was added.

The following five changes are **previously reviewed history**, retained in the
preceding candidate snapshot:

| Reviewed module | Accepted change |
| --- | --- |
| `application/inputs.py` | Defer the soak fingerprint import to `load_soak_policy`; ordinary scenario/environment loading no longer imports soak artifacts. |
| `plans/dispatch.py` | Import `PLANNING` only in the one-shot branch and `unique_soak_run_dir` only in the soak branch. |
| `runner/__init__.py` | Import soak directory/finalizer helpers only for the corresponding workflow or sealed outcome. Existing `check_run` and `run_and_record` definitions/callers remain. |
| `runner/soak.py` | Put `Status` behind `TYPE_CHECKING`, use postponed annotations and a string cast; no runtime experiment model import. |
| `devtools/quality.py` | Add the standard `if __name__ == "__main__": main()` guard. The documented module operation was previously a no-op; this adds no workflow selector. |

No blocking issue was found within the prior minimal changes or this presentation correction. The current delta is
separate from `provenance.changed_surface_modules`, which still compares the
whole candidate against the original archive. The archived `baseline_modules`,
`baseline_surface_sha256`, and original inventory/plan input hashes match the
previous report exactly. Any archive change causes generation to refuse refresh.

The prior independently rerun scoped characterizations remain **8 passed** in
[traceability-candidate-characterization.log](traceability-candidate-characterization.log):

- **Common import guard: 4 passed**, including a negative fixture that explicitly
  attempts an experiment import. The three positive operations run in fresh
  Python processes: load a deployment-lifecycle scenario/default environment;
  import `build_scenario_workflow` and assert it is callable; calculate a loadtest
  default run directory. The supplied pre-fix log has three failures and the
  negative guard passing. That log is retained as pre-fix characterization, not
  relabeled as a newly executed archived-baseline test.
- **Quality entrypoint: 4 passed.** The new test executes the module body via
  `runpy` with `subprocess.run` mocked. A simulated Ruff failure must raise after
  every configured check is attempted. Its pre-fix failure was `DID NOT RAISE
  SystemExit`. This is not a real quality-suite run or a fresh `python -m`
  subprocess invocation; those remain separate obligations.

The user-supplied combined common-boundary/soak log records **43 passed, 1 skipped**
and its type-check log records **0 errors, 0 warnings, 0 notes**. These logs were
read and hashed, not rerun or promoted into plan/E2E evidence. The sidecar's
own **19 guards** now pass separately, including dispatch/new-module/CLI/CI
negative fixtures and rejection of further changes to both dispatch and the
newly reviewed TUI module.

## Latest review: literal TUI labels

`WorkflowDashboard._format_step_label` now returns Rich `Text`. It parses only
the internal state icon with `emoji=False`, then appends the normalized task
label in bold and the error detail in dim as literal text. The phase table and
nested tree accept that renderable directly. This preserves literal markup-like
content and `:warning:` rather than interpreting it as an emoji. Existing title
normalization and raw task identity remain separate.

The provided `tui-literal-emoji-red.log` records **2 failed, 4 passed, 29
deselected**: both root and nested error rows expanded `error :warning: token`
into `error ⚠ token`. The independently rerun scoped command below passed
**all 173 TUI tests**, recorded in
[traceability-tui-literal-tests.log](traceability-tui-literal-tests.log). Tests
cover literal failure details, markup-like titles, nesting, and identity/display
separation. No workflow execution or E2E behavior is inferred from this result.

A concurrent formatter changed only the triple-quote style of `_GUARD` in
`test_common_import_boundary.py` during final validation. Reconstructing its
previous quote style reproduced the exact earlier file hash, and normalized
ASTs matched. This evidence-only delta is recorded explicitly; all four
clean-process tests were rerun and passed in
[traceability-common-import-format-tests.log](traceability-common-import-format-tests.log).
The test was not edited by this review, and no hash exception was introduced.

The provided pre-refresh full pure run recorded **6846 passed, 1 failed, 55
skipped, 265 deselected**. Its failure was the stale candidate hash for
`tui/workflow.py`; that hash is now reviewed and all 19 sidecar tests pass. The
full pure suite was **not rerun here** and no fresh full-suite PASS is claimed.
The current snapshot and test expectations are ready for the user's CI rerun.

Matrix runtime results are unchanged. The reported Java k8s candidate PASS and
ongoing Rust build remain in the user's separate pilot ledger until normalized
pair evidence is ready. The earlier Rust metrics limitation (issue 156) is not
resolved by this presentation change. No pair is promoted from exit codes,
substeps, or these unit/guard results.

## Common runner import boundary: current scope

The candidate AST evidence records 30 direct experiment-related import edges.
There are **zero forbidden eager edges from the four reviewed common modules**;
eight eager edges remain in the wider inspected set, including CLI/soak-specific
modules and `runner.soak` common policy. They are reported separately rather than
misclassified as common-root isolation failures. Function-local and
`TYPE_CHECKING` imports retain their scopes and guards.

**Declarative config imports are intentionally allowed:** the guard excludes
`nanolab.config` models/helpers from its denylist. `OneShotConfig`, `SoakConfig`,
`HeapAnalysisConfig`, and `queue_category` are distinct from experiment execution
modules. The denylist covers `nanolab.tasks.{soak,one_shot,heap_analysis}`,
`nanolab.plans.{soak,one_shot,heap_analysis}` prefixes and `nanolab.one_shot`.

**The dispatch case tests the import boundary only. It does not compile or run a
plan.** CLI/TUI cold-start isolation, all possible common operations, deferred
experiment lifecycle behavior and full plan E2E are not established. Therefore
the broader common-boundary matrix obligation remains BLOCKED, with the narrower
candidate characterization recorded separately as PASS. The same separation
applies to the mocked quality-entrypoint characterization and real quality gates.

**Existing reuse remains:** CLI imports/invokes `runner.check_run` and
`runner.run_and_record`; TUI invokes those same functions through `runner`.
The sidecar guard retains these actual call-site checks. No new shared API or
production refactor was introduced by this review.

## Remaining limits and review guards

The bounded scan fingerprints 164 NanoLab modules and records 4,743 conditions,
errors, iterations and composition observations. **110 surface modules lack a
curated source-to-contract link**, and every branch observation explicitly says
its execution coverage is unproven. Large counts are discovery breadth, not
verification completeness. Dynamic expansions, failure/cancellation cleanup,
performance samples, implementation identity, provider capabilities and artifact
equivalence still need row-specific execution evidence. Reflected registration,
transitive import closure and arbitrary embedded shell dispatch are not resolved.

`CONVENTIONS.md` mentions a `plans.release` compatibility alias, but the current
tree has neither `plans/release.py` nor a `plans/release` package. This discrepancy
is recorded as unresolved; the sidecar does not invent an alias.

Normalized module AST fingerprints deliberately fail conservatively on semantic
changes in the watched surfaces. New workflow constructors outside the known
folders, new CLI registrations, dispatch branches and CI workflows are detected
by negative fixtures. Comments/line shifts do not change the semantic guard.
Regenerating the snapshot requires review of changes and gaps; it does not prove
behavior, authorize infrastructure, or turn a BLOCKED result into PASS.

## Latest commands run

```bash
env -u NANOFAAS_ROOT .venv/bin/pytest --no-cov \
  -c packages/nanolab/pyproject.toml packages/nanolab/tests/test_tui*.py
.venv/bin/python scripts/evolution-traceability.py --write
.venv/bin/python scripts/evolution-traceability.py --check
env -u NANOFAAS_ROOT .venv/bin/pytest --no-cov \
  -c packages/nanolab/pyproject.toml \
  packages/nanolab/tests/test_evolution_traceability.py
.venv/bin/ruff check packages/nanolab/tests/test_evolution_traceability.py
```

## Prior import/quality review commands

```bash
env -u NANOFAAS_ROOT .venv/bin/pytest --no-cov \
  -c packages/nanolab/pyproject.toml \
  packages/nanolab/tests/test_common_import_boundary.py \
  packages/nanolab/tests/test_quality.py
.venv/bin/python scripts/evolution-traceability.py --write
.venv/bin/python scripts/evolution-traceability.py --check
env -u NANOFAAS_ROOT .venv/bin/pytest --no-cov \
  -c packages/nanolab/pyproject.toml \
  packages/nanolab/tests/test_evolution_traceability.py
.venv/bin/ruff check --config packages/nanolab/pyproject.toml \
  scripts/evolution-traceability.py
.venv/bin/ruff check packages/nanolab/tests/test_evolution_traceability.py
```

The `--write` operation reads the supplied local baseline archive and writes
only `traceability.json` and `traceability-matrix.jsonl`. `--check` needs no archive:
it compares current discovery with the reviewed sidecar and verifies the exact
reviewed candidate delta, historical snapshot, referenced evidence/input hashes
and unchanged baseline provenance. Generation imports neither NanoLab nor external product
source; it uses only Python AST, TOML, JSON, and local YAML definitions.
