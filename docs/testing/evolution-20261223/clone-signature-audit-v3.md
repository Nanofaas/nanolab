# V3 independent audit addendum — 2026-12-23

The delayed-bootstrap sampler resource-access race reported in
[the historical audit](clone-signature-audit-final.md) is fixed in this candidate.
A per-launch gate admits the target only after startup succeeds; publication is
inside `try`, and failure resets admission before releasing the gate. Cancellation
cannot admit the old worker when an immediate restart clears the shared stop event.
The relocated `Sampling` protocol and autoscaling compatibility re-export remain.

An unpublished native worker can still outlive failed startup until it is scheduled
and exits through the closed gate. There is no bounded native-bootstrap lifetime
claim; that cancelled worker cannot access sampler resources. Genuine pre-launch
failure does not wait for a worker that was never launched. Published workers are
joined on the failure path, retaining the primary failure and cleanup notes.

Validation of the exact source/test hashes below: the four regression cases first
failed for actual resource access; the final focused component run passed **138
tests in 2.00s**, including successful replacement-worker admission and cancellation
with/without immediate restart. Ruff passed; configured package basedpyright
reported **0 errors, 0 warnings, 0 notes**. These are the preceding fix run's actual
results, not a new full-suite or coverage run. Logs remain at
`/tmp/nanolab-delayed-bootstrap-red.log`,
`/tmp/nanolab-delayed-bootstrap-component-green.log`, and
`/tmp/nanolab-delayed-bootstrap-package-types.log`.

| File | SHA256 |
| --- | --- |
| `packages/nanolab/src/nanolab/tasks/loadtest/sampling.py` | `f9db7544b7229be466aa70bd8cf07728399f0a6e2fa7ea9ac402a4e3a680a4f3` |
| `packages/nanolab/tests/tasks/loadtest/test_sampling_lifecycle.py` | `e5c3428155d05a63b4fc1ba6ac0dcfebece8b135d94110aad788108a3fbd194e` |

## Exact clone and import results

[The v3 signature scan](clone-signature-audit-v3.json), rerun with the unchanged
scanner's `--current` option, finds **zero new duplicate signatures**: baseline
708, current 699, shared 699, removed nine. Duplicate lines remain **1,015 → 980**.
Platform's **5 → 17** remains the previously documented movement of existing
signatures; all nine changes in per-file signature occurrence counts are unchanged.
The frozen algorithm remains 50 tokens, minimum five physical lines, with its
original ignored-token set. Complete signature sets and locations are in JSON.

[The v3 source manifest](final-v3-source-sha256.json) contains exactly the same
368 production paths as the older `final-source-sha256.json`. Its hashes match the
v3 scan's source hashes. Relative to the post-cycle audit, **only sampling.py** has
changed. The old manifest and all earlier clone/import evidence remain unchanged.

[The newly captured import graph](final-v3-import-graph.json) uses Grimp **3.15**,
with 342 NanoLab modules in each mode. It is identical to the prior post-cycle
candidate graph. [Comparison against baseline](final-v3-import-cycle-comparison.json)
finds no added edges closing cycles in either default static analysis (including
type imports) or the mode excluding type-checking imports. This is a no-new-cycle
comparison, not a claim that the entire historical graph is acyclic.

Commands used, with outputs saved to the new v3 filenames:

```sh
env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/evolution-clone-signature-audit.py --current
env -u NANOFAAS_ROOT PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=packages/nanolab/src:packages/tui-toolkit/src .venv/bin/python scripts/evolution-import-cycles.py capture
env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/evolution-import-cycles.py compare docs/testing/evolution-20261223/baseline-import-graph.json docs/testing/evolution-20261223/final-v3-import-graph.json
```

## Read-only integrity review

Reviewed the relevant production diff against `07cf32ad`: sampler ownership/helper
and its three watcher consumers, runner callback/lazy imports, and TUI app,
aggregator, controller, presentation and rendering. The gate uses public threading
APIs; CPython-specific scheduling instrumentation is confined to the regression
test. The TUI callback still seeds actual selected runtime identities and keeps
future tasks visible; literal Rich text and failed/unexecuted states remain intact.
No additional concrete defect was identified in this bounded review.

All 368 production hashes were checked again after capture/review; prior evidence
hashes were also checked unchanged. This freeze step edits no production, tests,
metric tools, thresholds, or prior reports/traceability. It adds only the five v3
artifacts. No parity or whole-goal completion claim is made.
