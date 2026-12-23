# NanoLab evolution — verification report

**Goal INCOMPLETE.** Final idle package checks and coverage are recorded. NanoFaaS
remains read-only. The Rust metric limit is tracked in
[NanoLab issue 156](https://github.com/Nanofaas/nanolab/issues/156); the user
authorized independent NanoLab work to continue. No paid resources were used.
The six v3 pilot runs yielded five PASS and one FAIL.
Three standalone CLI variants passed execution/identity. Heap execution failed
the existing containment guard. These results do not establish full parity.
The initial v3 pure run failed a timing-bound test; its source run was skipped.
The separate idle run passed **7,002 pure tests** and **437 source tests**
(3 skipped), with **87.00% combined coverage**. Earlier failed checkpoints remain
separate. Final owned-infrastructure cleanup and external-checkout receipts are recorded.
All repository pre-commit checks pass (`final-v3-pre-commit.log`); substantive
goal gaps below remain unresolved.

## Candidate and structural change

Baseline: `07cf32ad8fe8c041ce09e4750190c4aac4473b4e`, initially clean.
Branch: `refactor/evolution-baseline-20261223`. The v3 freeze is
`final-v3-source-sha256.json` (368 production files; SHA256
`fb7db5e8909f93d58d29f5a0fccecb736c4d3c0da740fb9f733f4240a49c6444`).
`final-v3-installed-source-verification.json` records PASS with all 368 installed
files matching that manifest. Earlier `final-source-sha256.json` and package
receipts identify earlier candidates and remain separate. Product/BOM pins, tool versions,
measurement scope, thresholds and normalization rules are in `protocol.md`.

The [reuse map](reuse.md) connects rules, implementations, consumers and tests:

- One identity-check constructor emits the existing individually selectable
  steps for deployment and loadtest; image preparation was already shared.
- Sampler ownership/reverse cleanup and exception-safe worker launch are shared
  across the real adapters. Tests cover partial acquisition, timeout,
  cancellation, secondary cleanup failures, restart and repeated stop.
- One TUI formatter handles preview, live, composite, dynamic and cleanup text.
  Live rows use identities from the actual selected runner plan, retaining
  future-step visibility despite independently generated preview IDs.
- Ordinary application inputs/dispatch/run-directory operations no longer import
  experiment execution modules eagerly. No new runner, DSL or repository exists.
- Deferred metadata endpoints now fingerprint correctly for Kubernetes; literal
  endpoint journals retain their representation. Rust release metadata is
  interpreted independently of its provider.

Independent review found a concrete thread leak and a preview/runtime identity
gap; both received failing regressions before corrections. The historical review
and subsequent verification are retained in `candidate-review.md`.
The later delayed-bootstrap race also received four failing regressions and a
per-launch admission gate; **138 focused tests passed** on the final gate bytes,
with Ruff and package types passing. An unpublished native worker may remain
until scheduled, but cannot enter the cancelled sampler target, including after
immediate restart. This is not a synchronous native-thread termination guarantee.
See `clone-signature-audit-v3.md`; old helper coverage is not coverage of this gate.

## Three measurements

The scope includes all production Python in both packages, including new/moved
code. The original scanner bytes and the formatting-equivalence receipt remain
available losslessly. Counts are not LLM assessments.

| Measure | Baseline | After pilots | Final consolidation v3 | V3 change from baseline |
| --- | ---: | ---: | ---: | ---: |
| Duplicate token-bearing lines | 1,015 / 94,128 | 980 / 94,278 | 980 / 94,321 | −35 (−3.45%) |
| Functions/methods with CC > 15 | 353 / 4,214 | 353 / 4,223 | 353 / 4,228 | 0 (0%) |
| Maximum CC | 106 | 106 | 106 | 0 (0%) |
| SLOC in frozen redundant areas plus extracted helper | 3,574 | 3,641 | 3,654 | +80 (+2.24%) |
| All production SLOC | 87,691 | 87,820 | 87,856 | +165 (+0.19%) |
| Production Python files | 366 | 368 | 368 | +2 |

Sources: `baseline-metrics.json`, `post-pilots-metrics.json`, and
`final-v3-metrics.json`. The older `final-metrics.json` is an earlier checkpoint.
Optimization targets (−30% duplication, −30% high-CC functions, −20% maximum CC,
−10% redundant-area size) **are not met**. Cleanup/error handling and identity-safe
presentation add code; the high-CC count and maximum remain unchanged.

The exact v3 token-signature comparison finds **zero new duplicate signatures**:
699 shared, nine removed from the baseline's 708. Platform's 5 → 17 duplicate-line
increase comes from existing signatures moved out of validation workflow, not new
signatures. See `clone-signature-audit-v3.json`. This exact-token result is not a
claim about every semantic similarity. Grimp 3.15 finds **no new cycle-closing
import edges** in either default static analysis (including type imports) or the
mode excluding type-checking imports; see `final-v3-import-cycle-comparison.json`.
This does not claim the historical graph contains no cycles.

## Package verification — final idle v3 run

| Check | Baseline | V3 status |
| --- | --- | --- |
| Pure CI script, no `NANOFAAS_ROOT` | 6,844 passed | **7,002 passed** (6,914 main + 88 observation); 55 skipped, 265 deselected; exit 0 |
| Source contracts, explicit roots | 437 passed, 3 skipped | **437 passed, 3 skipped**, 7,049 deselected; exit 0 |
| Combined configured coverage | 86.93% | **87.00%**, above unchanged 86% minimum |
| Full branch coverage | 10,221 / 12,930 (79.05%) | **10,259 / 12,960 (79.16%)** |
| Changed production scope branch coverage | 608 / 734 (82.83%) | **645 / 764 (84.42%)**, all 19 changed files including new files |
| New sampler helper coverage | Not present | **77 / 77 statements; 20 / 20 branches (100%)**, current gate/protocol source; 5 excluded lines |
| TUI toolkit | 53 passed, 94.84% | **53 passed, 94.84%**, separate coverage file; `final-v3-tui-toolkit.log` |
| Package quality | Passed via direct runner | `final-v3-quality.log`: passed, including 7 kept import contracts and coupling |
| Built distribution / installed source identity | Earlier smoke retained | V3 wheel/sdist build succeeded; 368 installed production files match v3 manifest |
| Installed Python API, outside checkout | Earlier smoke retained | `final-v3-installed-api.json`: `/tmp`, dry plan, no run directory created |

The build attempts remain explicit: `final-v3-wheel-build-no-isolation.log` records
an unsuccessful attempt requiring setuptools; `final-v3-wheel-build.log` records
the successful build. Build/source flags and receipts were inspected read-only;
this report does not change them or infer live validation from installation.

The v3 main partition failed
`test_phase_failures_are_bounded_persisted_and_reaped[acquire-stubborn]` at
`packages/nanolab/tests/soak/test_prerequisites.py:640`: elapsed **3.261 seconds**
exceeded the test's **2-second** bound. It recorded **1 failed, 6,913 passed,
55 skipped, 265 deselected**. The observation partition then passed **88 tests**;
`final-v3-check-exits.txt` records **pure=1**, with no source run. This remains a
failed initial v3 checkpoint, regardless of follow-up outcomes.

The 11-case targeted follow-up recorded **baseline 10 passed / 1 failed**
(`release-stubborn`, 4.336 seconds against the same 2-second bound) and
**candidate 11 passed**. See `baseline-soak-timeout-followup.log` and
`final-v3-soak-timeout-followup.log`. This establishes a timing-bound failure in
baseline too and a passing candidate repeat, but does not erase the initial
candidate failure or prove concurrent load was its cause. No production fix or
threshold change is justified by these results alone; none was made.

The idle run completed after runtime/build work. `final-v3-idle-check-exits.txt`
records **pure=0** and **source_contracts=0**. Its logs are
`final-v3-idle-pure.log` and `final-v3-idle-source-contracts.log`; coverage comes
from `final-v3-idle-combined-coverage.json` (or its lossless gzip archive).
The initial `final-v3-pure.log` and `final-v3-check-exits.txt` remain separate
failed-checkpoint evidence; initial source coverage was skipped because pure failed.
No overlapping test or coverage run was started for this report.

`changed-scope-coverage-v3.json` compares the final idle JSON against
`baseline-combined-coverage.json.gz`. Its scope is the union of production
`git diff HEAD`, untracked production files, and the prior scope: **19 files,
including two new files**. It contains per-file summaries, full and scope totals,
exact input-byte hashes, and successful exit receipts. All 368 production hashes
still match the v3 freeze. Missing final coverage is never treated as zero.

Changed-scope branch coverage increases **1.59 percentage points**, but three
per-file percentages decrease: concurrency **55/62 → 50/58** (−2.50 points),
resources **16/24 → 12/20** (−6.67 points), and platform **53/56 → 60/64**
(−0.89 points). The new helper's full measured coverage is not proof of every
thread interleaving or runtime variant. The prior 64-statement/18-branch helper
measurement remains historical and is not relabeled as coverage of current bytes.

`final-v3-idle-plan-timings.json` contains **three PASS rows** after one warm-up
and seven repetitions each, against the unchanged 10% allowance. For container,
autoscaling and Kubernetes planning respectively, median changes are **−2.90%,
−2.67%, +1.18%** and p95 changes **−2.51%, −5.09%, −1.83%**. These are CLI-process
wall times for **offline planning**, with a retrospective baseline; they do not
satisfy the missing comparable service/E2E performance repetitions.

### Earlier package checkpoints (not v3)

The pre-v3 checkpoint recorded 6,971 pure passes, 437 source passes (3 skipped),
87.01% combined coverage and changed-scope branch coverage 644 / 762 (84.51%).
Those numbers remain historical in `changed-scope-coverage.json` and the earlier
coverage archive; they are not final v3 results.

The transitional v2 run **failed two exact-review guards after edits**:
`test_current_dispatch_and_workflows_match_reviewed_sidecar` detected changed
`sampling.py`; `test_reviewed_final_delta_preserves_baseline_and_prior_reviews`
detected changed lifecycle-test evidence. `final-v2-pure.log` records **2 failed,
6,908 passed, 55 skipped, 265 deselected** in its main partition, and **88 passed**
in the separate observation partition. This is a failed transitional checkpoint,
not a clean run or a final product regression verdict. The subsequent v3 sidecar
review/guard receipts are separate; they do not erase these failures.

## V3 runtime results and limits

`final-v3-pilot-executions.json` and `final-v3-pilot-summary.json` record six
completed runs: **five workflow PASS, one workflow FAIL**. All six recorded
identity and release-task checks pass. Both Kubernetes implementations completed
all **29 steps**, including image identity, invocation, queue burst and cleanup.

| Pilot pair | Java workflow | Rust workflow | Strict full-pair conformance |
| --- | --- | --- | --- |
| 1: container | PASS | PASS | BLOCKED |
| 2: autoscaling | PASS | FAIL | FAIL |
| 3: Kubernetes | PASS | PASS | BLOCKED |

**Three pairs executed; zero conforming strict full pairs: one FAIL and two
BLOCKED.** The known failure dominates missing proof; missing baseline,
observation and performance evidence remains explicit even for the failed pair.
Scoped HTTP comparisons pass for captured pilot 1/3 invocation exchanges, but
baseline pilot 1 raw exchanges and pilot 2 k6 invocation exchanges are missing.
V1-to-v3 comparisons concern earlier candidates, not an archived baseline.
No partial HTTP or cleanup PASS promotes a pair to full parity. Earlier pilot
checkpoints and baseline failures remain in `pilot-checkpoints.json`.

The Rust autoscaling run fails the unchanged completeness gate for **19 missing
required metric queries**, after k6 and replica checks; release tasks pass.
`platform-metrics-gap.md` distinguishes JVM/Netty applicability from absent generic
process/replica observations. Issue 156 remains open; no missing series was
replaced with zero and no threshold was relaxed.

All three source-free standalone CLI variants passed all **19 workflow steps** and
process identity: Java client/server, Java client with Rust server, and native Rust
client/server. `final-v3-cli-executions.json` records unset source environment,
`/tmp` execution, and zero workflow/identity exit codes. Standalone component
hashes and the absence of source-checkout entry points remain separately recorded.

**Strict CLI output parity still FAILS.** In `final-v3-cli-output-summary.json`,
baseline → v3 Java and Rust each have 15 matching / three different outputs and
nine passing / nine failing strict rows. V3 Java ↔ Rust has 14 matching / four
different outputs and eight passing / ten failing strict rows. V1 → v3 Java and
Rust comparisons also FAIL and remain explicitly earlier-candidate comparisons.
Temporary input paths, `changeId`, deployment instance IDs and contract differences
remain visible. Seven commands per Java-client capture lack their temporary input
bytes, so input equivalence remains BLOCKED. The native Rust client passed runtime
and identity but lacks wrapper-level raw command capture; its output equivalence
is BLOCKED, not fabricated. Comparator failures are not automatically established
normative platform defects: generated IDs, schema/format differences and missing
input proof require criterion-specific interpretation. Older comparisons remain
in `cli-output-differential.md`.

V3 heap execution again fails before deployment with **build context escapes the
bound workspace**, as the retained baseline did. `final-v3-heap-java.log` records
builder/registry release PASS and terminal INCONCLUSIVE; the attempted workflow
is a failed execution, not a successful heap measurement. `heap-access-limit.md`
separates the initial wrong-root harness error from this adapter failure. Earlier
123-pass heap component evidence, including Rust-target refusal, does not complete
the JVM path or live Rust diagnostic pair; there is no heap duration exemption.
Collected final metadata, journal, terminal record, measurement verdict and helper
receipt are retained under `evidence/heap-java-final-v3-failed`.

`final-v3-resource-absence.json` independently records **nine PASS checks**:
four exact control-plane container IDs absent, two exact Kubernetes namespaces
absent, and no owned CLI server artifact running at three recorded PIDs. These
checks corroborate the named resources only; they do not prove exhaustive
historical resource, image/registry or port absence. Raw evidence and receipt
hashes are retained in the v3 pilot/CLI summaries.

Final cleanup receipts add the following evidence:

- `final-v3-infrastructure-cleanup.json`: owned `nanolab-evolution` Minikube
  profile deletion and Gradle `--stop` using the owned cache both returned **0**.
- `final-v3-docker-state.json`: **no owned runtime remains**; the only recorded
  running container is the preserved pre-existing BuildKit container.
- `final-v3-external-checkouts.json`: all **six external checkouts are clean** and
  remain at their recorded pins (platform, Java, Rust, functions, SDKs and official
  CLI build checkout). NanoFaaS source remains unchanged.

These are completed coordinator receipts. All pre-commit checks pass. The first
pre-commit attempt reformatted only a Python example in the historical audit
document; production/test bytes and raw data remained unchanged. Cleanup and
repository checks do not resolve the functional/parity gaps below.

## Completion gaps

The initial preset/CLI discovery and bounded traceability sidecar are **not a
complete frozen inventory of every dynamic/provider/access/error variant**.
`traceability.md` explicitly retains its gaps and unmapped modules. Its **55 bounded obligations (51 mandatory and four one-shot/soak E2E
exemptions)** are not the full denominator and must not be presented as complete
inventory coverage or runtime successes. The frozen matrix retains its earlier
all-BLOCKED snapshot. `final-v3-obligation-status.json` / `.md` overlay all 55 IDs
without rewriting it: **4 FAIL, 47 BLOCKED, 4 unchanged E2E exemptions**, with
**51 mandatory obligations** and no whole-obligation PASS. Known failures dominate
missing proof; blocked variants remain explicit even on failed rows. These four
FAIL verdicts are **not four candidate regressions**:

| Failed bounded obligation | Evidence and checkpoint distinction |
| --- | --- |
| Loadtest E2E | V3 Rust lacks 19 required metrics; baseline Rust also failed a metadata precondition, not an equivalent successful baseline |
| Heap-analysis E2E | Baseline and v3 intended Java attempts fail workspace containment; Rust heap remains BLOCKED; terminal measurement remains INCONCLUSIVE |
| Validation E2E | Baseline intended Java/Rust Kubernetes attempts fail journal serialization (`Resource` not JSON serializable); candidate broad obligation remains BLOCKED despite passing scoped pilots |
| CLI E2E | Strict differential FAIL under frozen rules; missing input bytes/native output remain BLOCKED; normative platform-defect attribution is not established for every difference |

Source-and-distribution E2E remains BLOCKED with scoped identity/selection
successes; unrelated metrics, heap and CLI criteria do not automatically fail it.
The local three-pair pilot ledger does not replace a complete matrix. No 100%
parity claim is supported.

Remaining obligations include that complete inventory/matrix, unsupported or
unconfigured provider/access capabilities, full heap execution, metric contract
resolution, final normalized comparisons and seven comparable service-performance
repetitions. Offline plan timings are separate from E2E performance; one observed
k6 sample cannot prove the required medians/p95 non-regression.

Commands and root semantics: [reproduce.md](reproduce.md). Raw-byte hashes,
lossless-storage receipts, test logs and snapshots are adjacent to this report.

Final artifact integrity: `final-v3-artifact-integrity.json` verifies 483 original-byte entries and six CLI captures. The final coverage JSON is stored losslessly as gzip; `final-v3-lossless-storage.json` retains its original hash and logical filename. Raw log whitespace is preserved under the repository’s existing pre-commit exclusions; the code/document diff check excludes only those raw log/patch artifacts.

## Delivery

The user authorized commit and push of `refactor/evolution-baseline-20261223`
after verification. The first commit attempt lacked a Git identity, as recorded
in `final-v3-commit-identity-missing.log`. The retry uses the authenticated
GitHub account's noreply identity for this commit only.
