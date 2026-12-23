# Evolution evidence ledger

This is work in progress, not a completion report. The user goal remains active.

## Baseline

- Clean initial revision: `07cf32ad8fe8c041ce09e4750190c4aac4473b4e`.
- Frozen measurement rules: [protocol.md](protocol.md).
- [baseline-metrics.json](baseline-metrics.json): 366 production files,
  87,691 SLOC, 94,128 token-bearing lines, 1,015 duplicate token-bearing
  lines, 4,214 functions/methods, 353 with CC > 15, maximum CC 106;
  identified-area SLOC 3,574. No post-pilot measurement yet.
- [baseline-inventory.json](baseline-inventory.json): 110 scenarios, 48
  recipes, 19 CLI commands/groups; configuration schemas, defaults and
  environment examples included. The negative inventory guard adds an
  unlisted preset and proves the same check rejects it.
- [baseline-plans.jsonl](baseline-plans.jsonl): 307 preset/provider shapes,
  228 compiled, 79 blocked with diagnostics. These are discovery rows,
  **not a completed mandatory E2E matrix**. They include intentionally rejected
  archived `release.yaml`, compare-only inputs, and examples missing operator
  inputs. Topology includes task IDs, classes, owned resources and dependencies.
  Plan arguments, Python-only variants, access modes and dynamic expansions
  still need a full traceability review. Do not equate example configurations
  with authorized infrastructure or every catalogue shape with a valid run.
- Pure suite: 6,756 + 88 = 6,844 passed, 55 skipped, 265 deselected.
  See [baseline-pure-unrestricted.log](baseline-pure-unrestricted.log).
- Source contracts: 437 passed, 3 skipped. Combined branch coverage 86.93%,
  threshold 86%, in [baseline-combined-contracts.log](baseline-combined-contracts.log)
  and [baseline-combined-coverage.json](baseline-combined-coverage.json).
- Lifecycle characterization: 236 passed before changes, with per-file branch
  evidence in `baseline-lifecycle-coverage.json`.
- Ruff, basedpyright and seven import contracts pass; cross-project imports
  pass in `baseline-quality-invoked.log`. The documented `python -m
  nanolab.devtools.quality` command exits without invoking main on the baseline;
  the actual check used `python -c 'from nanolab.devtools.quality import main; main()'`.
- tui-toolkit: 53 tests pass, coverage 94.84%; NanoLab workflow/controller/event
  characterization: 33 passed. Aggregator characterization recorded separately.

The first pure run hung in the restricted sandbox at a mocked async/thread
test. The same 19-test file passed outside it in 0.54 seconds. Restricted
contracts initially failed with an uninitialized SDK gitlink (76 failures)
and loopback/Helm sandbox restrictions (7 failures). With the CI gitlink and
an unrestricted test process, all 437 contracts passed. Failed setup logs
are retained; these are not regressions in the candidate.

## Ordered pilot 1: container deployment

Java baseline executed successfully, with live image ID
`sha256:113415836ff1c324c214eb72553f18d524bf62cfff8058991d73bd70da99fecb`.
Metadata, image checks, distribution and journal are retained under
`evidence/container-java-baseline/`. Exit code alone is not the parity verdict;
raw HTTP payload/error/callback capture remains to be expanded.

The Rust counterpart preserves modules and the JVM word-stats function. Its
recipe uses Rust launch arguments rather than the forbidden JVM `config`
section. An explicit `nanofaas.deployment.default-backend=container-local`
argument is also rejected by this Rust build. Both unsuccessful configuration
attempts are retained. The final input follows the official Rust recipes:
select the container provider module and keep `--metrics-profile=advanced`.
No NanoFaaS files or pins were edited to obtain it.

That Rust server started, then **baseline NanoLab failed its metadata check**:
the expected distribution declares Rust profile `release`, and the server
reports variant `release`, optimization `3`. NanoLab translated this only for
the Kubernetes and containerd modules. This is a NanoLab adapter defect,
not evidence of a platform metadata defect. Raw records are in
`evidence/container-rust-baseline-failed/`; the runtime image check was never
reached, so this row lacks the successful live-image check required for parity.

Regression: extend the existing metadata contract test to container. Result:
1 failure (`container-rust`), 8 passes. Candidate: remove the provider filter
from the Rust profile rule, retaining module, revision, dirty-state, variant
and optimization validation. Targeted candidate tests: 80 passed.

Identity-probe construction was extracted to `tasks/platform.py` without
changing task types, IDs or dependencies. Validation uses it; loadtest adoption
is pending the ordered pilot gate. Seven characterization/negative tests pin
both consumers and Kubernetes. Container CLI plan is byte-identical to baseline.
This extraction currently has one caller and is not yet a demonstrated reuse
improvement; consolidate with the second consumer or remove it if blocked.

## Independent regression evidence

Eight sampler regression cases fail on baseline (see
`sampling-regression-red.log`): reverse ownership release, repeated stop,
partial acquisition, secondary cleanup failures, timeouts and cancellation.
They are deliberately unimplemented at this stage. No sampler production code
has changed, and the final suite is not green while these cases remain open.
Inspect Sonata resource/compose primitives before implementing the correction;
preserve the existing direct task/adaptor entry points.

## Outstanding gates

Complete pilot 1 candidate Java/Rust, then baseline/candidate autoscaling and
Kubernetes in that order. Complete access-mode and dynamic-row inventory;
capture observable HTTP contracts, running identities and cleanup, compare
Java/Rust separately from before/after. One-shot/soak exemptions do not remove
their component and fault-test obligations. Heap requires JVM execution and a
recorded Rust limitation, not a third exemption. No cloud runs or remote
publication are authorized; keep their missing evidence BLOCKED.

Performance repetitions are not yet collected. Existing plan durations are
single diagnostic samples, not the seven-repetition protocol. Any measurements
of unchanged initial code after the first edit must use the exported baseline
under `/tmp/nanolab-evolution-baseline-code` and be identified as retrospective.
Do not present them as measurements taken before editing.

No final inventory coverage, post-pilot metrics, consolidation metrics, full
candidate E2E matrix or final review has been completed.

## Progress update after the second pilot baseline

Pilot 1 candidates completed on Java and Rust; evidence is under
`evidence/container-{java,rust}-candidate/`. The Rust live image ID is
`sha256:5d859c02def043cb9b15a1eaf5d7cc09a97592f4510a3891ce8fd7c52dfa8aa1`.
Raw HTTP evidence is still incomplete, so these successful workflows are not
by themselves a conforming parity pair.

The shared identity constructor now has both validation and loadtest consumers.
The autoscaling plan remains byte-identical to baseline. Java autoscaling
baseline completed, including k6, replica verification and resource release;
Rust autoscaling baseline is running against the archived initial package.

The sampler regression cases are now implemented by a narrow shared start/stop
adapter: successful acquisitions only, reverse release, idempotent stop,
continued cleanup and primary-error preservation. Sonata still owns workflow
resources. Existing direct Python sampler/task APIs prevent blindly replacing
these adapters with an engine-only compose scope. A ninth regression caught
lost nested cleanup notes; it failed first and now passes. All 206 loadtest
component tests pass. Configured basedpyright reports zero errors/warnings.
An accidental root-level basedpyright invocation checked unconfigured scripts
and tests; its output is retained separately and is not the package CI check.

TUI preview slots now use task IDs, including repeated/renamed titles. One
formatter hides ordinal prefixes in preview, dashboard, nested steps and logs.
Finalization resolves remaining rows to skipped/cancelled. Targeted TUI tests:
103 passed; additional narrow-terminal coverage is in progress.

This update supersedes earlier pending statements above; no completion claim.

## Independent boundaries and quality command

A clean-process negative import finder detected three common-operation failures:
loading ordinary inputs, importing scenario dispatch and using ordinary runner
run-directory defaults eagerly loaded experiment execution modules. The imports
now occur only in the relevant experiment branches; the soak status type import
is type-checking only. Four boundary tests (including the negative guard) pass.
The neighboring soak CLI tests preserve their assertions and mock the actual
finalizer where it now resolves: 43 passed, 1 skipped together with the guard.
Configured basedpyright reports zero errors/warnings. Declarative experiment
configuration models remain shared; the guard excludes those models deliberately.

The documented `python -m nanolab.devtools.quality` silently did nothing on the
baseline. A negative test injected a Ruff failure and proved that it escaped the
command (DID NOT RAISE). Adding the standard module entrypoint makes it invoke
the existing quality runner and propagate failures after attempting every check.
All four quality tests pass. No checks, thresholds or versions changed.

The first wheel smoke outside the checkout passed with dependencies constrained
by the original lockfile. It preceded the last presentation/import-boundary
changes and must be repeated on the final wheel.

Retrospective offline plan timings completed before the import-boundary change:
all three cases satisfy the frozen tolerance, with seven raw samples per phase.
These are not E2E performance repetitions and need a final-candidate rerun.

## Authorized continuation

The user requested continued NanoLab work with NanoFaaS read-only and an issue
for the metric limit. Created https://github.com/Nanofaas/nanolab/issues/156
using the local GitHub client after the connector returned integration HTTP403.
This issue is the only authorized remote mutation; no push is authorized.
The metric failure remains in the mandatory denominator. Independent work resumes.

## Continued candidate verification

Kubernetes baseline Java/Rust both failed before execution: the metadata task's
journal payload contained a deferred Resource endpoint. A regression failed first
(`k8s-journal-red.log`); the task now uses the existing HTTP endpoint identity
helper for resources and preserves literal endpoint payloads. Eight identity
plan tests pass. Java Kubernetes then completed all 29 steps including runtime
image checks, invocation, queue burst and reverse cleanup; evidence is in
`evidence/k8s-java-candidate`. Rust Kubernetes is still being verified.

The first resumed pure suite found exactly one failure (6846 passed): the
workflow discovery guard detected the reviewed literal Rich Text renderer change.
The frozen baseline is retained while this candidate delta is independently
reviewed. Quality checks pass, as do the installed wheel smoke and documented
Python planning example from `/tmp`; the latter creates no run directory.
These checks precede the following review corrections and require a final rerun.

The independent review reproduced interrupted thread startup leaving a watcher
unowned. Six new real-thread regressions (three concrete samplers, before/after
launch) failed first. The shared `start_sampling_thread` now compensates launch
failure before transferring ownership. All 216 loadtest component tests pass.
The review also identified fresh UUIDs between preview and actual execution;
that TUI integration correction is in progress. Neither finding touches NanoFaaS.

## Final candidate v3 freeze

Issue 156 tracks the pinned Rust autoscaling metric limit; the user authorized
continuation while NanoFaaS stays read-only. Independent signature comparison
found zero new duplicate signatures, but reproduced cancellation before a native
worker publishes its identity. Four new regressions first failed. The shared
launch admission gate now prevents the cancelled worker accessing sampler
resources, including after immediate restart. Published workers are joined;
unpublished native bootstrap can briefly outlive failure without resource access.
The focused run passes 138 tests. See `clone-signature-audit-v3.md` for the limit.

V3 freezes 368 production files in `final-v3-source-sha256.json`; all installed
wheel bytes match (`final-v3-installed-source-verification.json`). No new import
cycle edges were found in either analysis mode. Exact inventory review passes
32 guards. The v2 suite overlapped the last edit and correctly failed two frozen
inventory guards; it is retained as a transitional checkpoint, not a final pass.
The v3 full suite and runtime replays run only after the new freeze. No production
or characterization test edits are planned during these checks.

Pure tests and official build preparation can overlap. Their incidental wall
times and single k6 samples are not the seven comparable service-performance
repetitions required by the goal. Offline timing is deferred until these loads
finish. Existing strict CLI output differences remain FAIL/BLOCKED as reported;
matching exit codes are not substituted for contract parity.
