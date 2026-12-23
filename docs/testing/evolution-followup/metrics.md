# Problem 2 — runtime-specific metrics applicability

Implemented a bounded NanoLab correction for the Rust autoscaling pilot. This is
not a live-pilot PASS: the recorded set of 19 missing required queries still has
**12 generic required gaps** after excluding seven JVM/Netty requirements that do
not apply to Rust. No platform changes, Docker operations, thresholds, traceability
updates or commits were made.

## Provenance and behavior

The existing loadtest plan passes its recipe distribution resource into
`CapturePrometheusTask`. At execution, the task resolves that acquired, validated
`RecipeDistribution` through Sonata `TaskInputs`, then uses
`control_plane().sdk`. The existing recipe workflow performs running metadata and
image identity checks before load. No SDK is inferred from filenames, function
runtime, missing Prometheus samples, a raw/stale `build-metadata.json`, or a native
build label. An unsupported SDK/mode combination fails closed before capture.

`metrics/applicability.py` contains an explicit 20-name allowlist of Java-only
JVM/GC/JFR and Reactor Netty queries already in the catalogue. It excludes only
those exact names when the acquired control-plane SDK is Rust. Function-scoped
suffixes and unreviewed names do not inherit an exemption. The seven formerly
required names in the observed pilot are heap usage, live/runnable JVM threads,
Netty active/total connections and summed/per-loop event-loop backlog. The other
13 names are existing optional Java GC/JFR observations.

Excluded queries are not sent to Prometheus and receive no fabricated points or
zeroes. Recipe snapshots record `control_plane_sdk` and a separate
`not_applicable_queries` mapping with original expression, original catalogue
required flag, and reason. Applicable series retain their normal required flag
and missing/error handling. Legacy snapshots without recipe provenance retain
their previous shape and behavior. Java JVM and Java native requirements remain
unchanged, including the existing per-run heap policy.

Process uptime/CPU, all replica snapshot metrics, HTTP success counts/time, queue,
scaling, completion and workload metrics remain subject to the existing strict
catalogue and gate. K6 thresholds are unchanged. In the reproduced observed gap
set, all 12 generic missing queries are still recorded empty and fail the gate:
process uptime and CPU; replica entries, age, refresh queue depth/active/rejected/
failed/count/sum; HTTP success count and sum. Removing these remaining requirements
would hide an unresolved metrics contract, so this correction does not do that.

The policy module imports no task/query models, avoiding a catalogue/task import
cycle. Read-only Grimp comparison against the v3 graph found no new cycle-closing
edges in default static or type-import-excluded mode.

## Tests and verification

Regression tests execute the real post-run loadtest builder and capture task
inside a Sonata composite with an acquired distribution resource. Only external
k6/Prometheus/resource acquisition are represented by deterministic fixtures.

Before production changes: **2 failed, 3 passed**. Verified Rust failed on seven
inapplicable required queries; the observed pilot fixture still reported 19 gaps
where the new contract requires 12. Java JVM, Java native and legacy cases passed.
The retained red log is `/tmp/nanolab-runtime-metrics-red.log`.

After correction: **323 passed, 53 deselected in 1.17s** across loadtest, metrics,
and affected planning suites, using `--no-cov` and excluding source-dependent
contracts. After strengthening assertions, the focused suite passed **8 tests in
0.36s**. It covers successful Rust applicability, all 12 generic gaps remaining
fatal, stale metadata not opting legacy/Java into Rust, invalid acquired identity,
unchanged K6 threshold failures, unreviewed/suffixed metric names, and explicit
not-applicable evidence without invented points. Logs:
`/tmp/nanolab-runtime-metrics-green.log` and
`/tmp/nanolab-runtime-metrics-focused-green.log`.

Ruff check/format pass. Scoped basedpyright reports **0 errors, 0 warnings, 0 notes**
(`/tmp/nanolab-runtime-metrics-types.log`). These were the initial component checks. The [final run](README.md) includes CI, coverage, source contracts and live Java/Rust results.

```sh
env -u NANOFAAS_ROOT PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest --no-cov -p no:cacheprovider -m 'not nanofaas' -q \
  packages/nanolab/tests/tasks/loadtest packages/nanolab/tests/metrics \
  packages/nanolab/tests/plans/test_loadtest.py \
  packages/nanolab/tests/plans/test_runtime_comparison.py \
  packages/nanolab/tests/plans/test_function_runtime.py
```

Changed implementation paths: `metrics/applicability.py`, `plans/loadtest.py`,
`tasks/loadtest/__init__.py`, and `tasks/loadtest/tasks.py` under
`packages/nanolab/src/nanolab/`. New regression file:
`packages/nanolab/tests/tasks/loadtest/test_runtime_metrics.py`.
