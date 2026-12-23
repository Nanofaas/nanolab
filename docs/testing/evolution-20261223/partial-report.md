> Historical checkpoint: the user subsequently authorized continuation with
> NanoFaaS read-only. The limit is tracked in [issue #156](https://github.com/Nanofaas/nanolab/issues/156).
> See progress.md for subsequent evidence; this checkpoint is not a final report.

# Partial result — awaiting the platform decision

**The goal is not complete.** Work is on NanoLab branch
`refactor/evolution-baseline-20261223`, based on clean revision
`07cf32ad8fe8c041ce09e4750190c4aac4473b4e`. Changes are currently uncommitted.
No push or remote publication occurred. The five pinned temporary product
checkouts remain clean. Only the pre-existing BuildKit container remains active.

The requested stop point was reached at the second pilot: Rust passes the load
and replica checks, but lacks required observations. The direct reproduction and
minimal proposed platform intervention are in
[platform-metrics-gap.md](platform-metrics-gap.md). No platform change was made.
A user decision is pending before further implementation or infrastructure work.

## Implemented NanoLab changes

- One constructor now emits the same recipe metadata/image checks for validation
  and loadtest, preserving individual IDs, dependencies, selection and journaling.
  Existing image preparation/registration already shared `add_platform` and was
  retained. Rust metadata interpretation now applies to the container provider.
- Sampler ownership shares reverse cleanup, partial-start compensation, repeated
  stop handling and primary-error preservation, including nested cleanup notes.
- TUI rows use compiled IDs independently of repeated/changed titles. A central
  formatter hides ordinals and applies the title convention; terminal/finalization
  events resolve waiting rows. Error details escape Rich bracket markup.
- Common inputs/dispatch/runner operations defer experiment execution imports.
  The documented quality-module command now actually invokes its existing checks.
- Added reproducible inventory, traceability, negative guards, raw evidence and
  the [existing Python operations](../../python-api.md). No second project,
  workflow engine or product-source inspection test was introduced.

See [reuse.md](reuse.md) for rule/implementation/consumer/test mappings.

## Measured partial candidate

This is an **interim** measurement, not the required post-three-pilot or final
consolidation snapshot. All 368 production Python files, including extracted
code, are included. Identified-area totals include the new sampler module.

| Measure | Initial | Partial candidate | Change |
| --- | ---: | ---: | ---: |
| Production SLOC | 87,691 | 87,802 | +111 (+0.13%) |
| Duplicate token-bearing lines | 1,015 / 94,128 | 980 / 94,261 | −35 (−3.45%) |
| Functions/methods with CC > 15 | 353 / 4,214 | 353 / 4,222 | 0 (0%) |
| Maximum function CC | 106 | 106 | 0 (0%) |
| Identified-area SLOC | 3,574 | 3,627 | +53 (+1.48%) |

The optimization targets are not met. The small shared identity extraction
removes demonstrated duplication; explicit resource-failure handling and TUI
identity handling add code. No claim is made that this justifies stopping the
required consolidation review. No complexity was moved outside the production
measurement scope to improve these totals.

Raw results: `baseline-metrics.json`, `partial-candidate-metrics.json`.
The scanner was formatted for repository checks: its original bytes are retained,
the Python AST is identical, and remeasuring the initial archive produces exactly
the original result except the self-reported tool digest. See
`metric-tool-format-equivalence.json`; thresholds/scope/algorithm are unchanged.

## Validation performed and limits

Baseline pure tests: 6,844 passed, 55 skipped, 265 deselected. Source contracts:
437 passed, three skipped; combined branch-aware coverage 86.93%. These results
precede candidate implementation and are **not final-candidate validation**.

Candidate focused evidence includes 206 loadtest component passes, then 13 deep
sampler cases; 171 TUI passes; 43 passes/one skip for common-import boundaries and
soak CLI; four quality-runner cases. Counts overlap and are not an aggregate suite
count. Configured basedpyright reports zero errors/warnings. The first installed
wheel smoke passed outside the checkout with locked dependency constraints, but
predates the latest import/presentation changes and needs a final rerun.

The TUI audit subsequently identified an additional pre-existing detail-display
limit: literal `:warning:` text becomes an emoji through Rich. Bracket escaping
fixes the demonstrated crash but does not preserve that literal spelling. This
case remains unresolved; zero presentation violations is not claimed.

Seven repetitions of each offline pilot plan satisfy the declared tolerance,
using a retrospectively measured initial archive. These samples predate the last
common-import change. Service E2E performance has only single pilot samples;
throughput/latency non-regression under the required repeated protocol is unproven.

## Ordered pilot execution evidence

PASS below means the particular recorded workflow completed its checks, not that
the entire normalized Java/Rust contract or final-candidate replay is complete.

| Source/local pilot | Baseline Java | Baseline Rust | Intermediate candidate Java | Intermediate candidate Rust |
| --- | --- | --- | --- | --- |
| Container lifecycle | PASS | FAIL: NanoLab metadata adapter | PASS | PASS |
| Container autoscaling | PASS | FAIL: same metadata adapter | PASS | FAIL: 19 missing required metric queries |
| Kubernetes lifecycle | BLOCKED: not run | BLOCKED: not run | BLOCKED: not run | BLOCKED: not run |

Both first-pilot candidate servers have verified live-image evidence. The second
Rust server also has verified identity and clean source metadata. Its HTTP/k6,
autoscaling and cleanup substeps pass, but its final metric completeness gate
fails. Missing generic metric capability prevents a conforming pair; JVM/Netty
query applicability is a distinct NanoLab follow-up. Neither is silently waived.

The [traceability sidecar](traceability.md) records 54 bounded obligations, 50
mandatory and four E2E-only one-shot/soak exemptions. It explicitly lists gaps;
it is **not a completed, variant-expanded mandatory E2E inventory**. Its unverified
rows remain BLOCKED. No complete conforming Java/Rust pair is certified by this
report. Heap JVM execution and Rust incompatibility handling remain unverified.

## Work still required

Resolve the platform-contract decision without weakening missing-data checks;
finish pilot 2, then pilot 3; complete supported access/provider/dynamic inventory
and source-free distribution/external proofs; verify experiment component/fault
obligations and real JVM heap analysis; perform both remaining measurement stages
and the consolidation review. Run full candidate CI checks/branch coverage,
installed-wheel checks, the final mandatory E2E matrix and a whole-branch review.
Record all unavailable authorized environments as BLOCKED, never as exemptions.

[reproduce.md](reproduce.md) contains explicit roots, pins, pilot inputs, test and
measurement commands. [progress.md](progress.md) retains the chronological
ledger; this report and the platform gap describe the current stop point.
