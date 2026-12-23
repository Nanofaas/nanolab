# Evolution verification protocol

Frozen before production edits, 2026-12-23. Baseline NanoLab:
`07cf32ad8fe8c041ce09e4750190c4aac4473b4e`, clean working tree;
origin `git@github.com:Nanofaas/nanolab.git`.
Branch: `refactor/evolution-baseline-20261223`.

## Inputs and ownership

CI platform revision: `4289bdbc71ba1de249883905021b5d097801fcda`.
Its BOM selects Java `2c387a4ba35fe839010838392d3b55911f35ba64`
(0.24.0), Rust `8a5149a5792c4c0ff04d85323ed312f8402ed0c7`
(0.1.0), functions `314d6dac41107b4a13db32a39fcad28ac3322caf`
(0.1.0), SDKs `2dfcf116793a517b6fd3da2fcc9ecfc1dd6412cd`
(0.25.0), Gradle plugin 0.3.0. BOM contains no prebuilt image digests.

Only NanoLab code may change. Temporary clones under
`/tmp/nanolab-evolution-{platform,java,rust,functions,sdks}` hold pinned
inputs. Official builds may write generated outputs there. No source edits,
pin changes, publishing, pushes, paid resources or deletion of existing resources.
The host is Linux aarch64, Python 3.12.14, uv 0.12.9, JDK 25.0.4.
Dependencies come unchanged from uv.lock (Sonata 0.7.1).
Docker is accessible with sandbox escalation; initially no control plane runs.
One unrelated buildkit container exists and must be preserved.
There is initially no current Kubernetes context.

`NANOFAAS_ROOT` is unset for pure tests; Java root for `-m nanofaas`
contracts; platform root for recipe plan/run. Set functions and SDK roots
explicitly for each source-dependent invocation. Do not export a global root.

## Deterministic measurement scope

Three snapshots: baseline, after ordered pilots, after consolidation.
Measure all Python under `packages/nanolab/src/nanolab` and
`packages/tui-toolkit/src/tui_toolkit`, including shipped Python assets and
new/moved code. No tests, generated build outputs or installed dependencies.
Record per-file denominators as well as totals.

Use Radon 6.0.1 for function/method CC and raw SLOC. Count CC > 15 and
maximum CC; do not count class aggregate blocks as functions.
Use a versioned Python token-window clone detector: exact token text and type,
ignore comments, layout, encoding and end markers; minimum 50 tokens spanning
at least 5 physical lines at each occurrence. Count the union of participating
nonblank, non-comment lines per file, including the first occurrence. No
identifier or literal normalization. This conservative exact-clone metric is
not comparable to jscpd's default percentage. Freeze the implementation before
baseline and retain its digest in every result.

Candidate redundant areas, to verify with code and plan evidence before editing:
`tasks/loadtest/{__init__,concurrency,resources}.py` sampler lifetimes;
`tasks/platform.py`, `tasks/validation/workflow.py`, `plans/loadtest.py` image
preparation/registration decisions. Freeze SLOC for these areas and include
any extracted replacement files in subsequent area measurements.

Targets: duplicate lines -30%; functions CC > 15 -30%; maximum CC -20%;
redundant-area SLOC -10%. Report deviations rather than altering the sample.
When baseline is zero, report absolute differences only.

## Behavior and performance

Inventory presets, public commands, dispatch branches, providers, supported
access modes and dynamic selections before production changes. A preset is
not by itself a complete workflow inventory. Preserve raw compiled plans,
resource ordering, task arguments and dependencies. Unsupported combinations
are negative tests, never additional supported matrix cells.

For each mandatory row record baseline/candidate Java/Rust separately.
Statuses: PASS, FAIL, BLOCKED, EXEMPT-ONE-SHOT, EXEMPT-SOAK. Missing identity,
capability or environment is BLOCKED, observed contract violation FAIL.
Failures and blocks stay in the mandatory denominator. Executed and conforming
pairs are separate counts. Heap Rust diagnostic success does not complete a pair.

Normalize only generated run IDs, execution IDs, timestamps, ephemeral ports
and workspace prefixes; preserve statuses, payloads, errors, retry counts,
resource ownership and cleanup. Exact semantic comparison for contracts;
metrics require equivalent labels and units. Scientific thresholds stay local.
Identity must use running image ID/digest or executable hash with verified
source provenance, never recipe names alone.

Performance: one warmup, seven measured repetitions, sequential on the same
host with identical inputs. Keep each duration and throughput sample. Report
median and nearest-rank p95. Allow 10% or twice baseline relative median
absolute deviation, whichever is larger; declare noisy/unavailable evidence
instead of claiming improvement. Separate offline plan timing from E2E timing.

## Checks

Baseline and final: `env -u NANOFAAS_ROOT uv run --locked --all-packages
--all-groups bash scripts/test-pure.sh`; the script itself clears the root.
Run the CI source-contract command with explicit Java/platform/functions/SDK
paths; Ruff, basedpyright and import-linter for both packages; branch coverage
with the package coverage config. No threshold reductions or deleted guards.
Run wheel checks outside checkout, and ordered pilots on both implementations.
Run every new fast guard against a negative fixture before adding it to CI.
Recheck source Git status and final NanoLab diff after the last edit.

## Tool-format receipt

The initial scanner's exact bytes remain in `baseline-metric-tool.txt`, matching
`baseline-metrics.json`. Before final linting, Ruff formatting was applied to
the versioned script. `metric-tool-format-equivalence.json` records both SHA-256
values and an independently computed identical Python AST digest (attributes
excluded). No algorithm, threshold, scope or denominator changed. Reproduce the
initial metrics with both scripts against the initial source archive and require
all fields except the self-reported tool digest to match before comparing later
measurements. Keep the original baseline result unchanged.

## Observed root semantics clarification

The non-recipe heap-analysis preset requires the Java product checkout as
`NANOFAAS_ROOT`, unlike the three recipe pilots. Its image planner resolves
`tools/native-java/Dockerfile` there. The first attempted heap baseline used the
platform root and failed before deployment; that is a harness setup error,
retained in `baseline-heap-java.log`, not a platform defect. The corrected
attempt uses the pinned Java root and a fresh isolated workspace
(`baseline-heap-java-product-root.log`). No input revision was changed.
