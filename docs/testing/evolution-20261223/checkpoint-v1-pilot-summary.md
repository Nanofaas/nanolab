# V1 pilot checkpoint summary

This retrospective summary is tied to the exact sequencer snapshot linked in the JSON report. It is not a v3 result. Overall **FAIL**: the observed Rust pilot 2 violation dominates missing proof. Strict pair 2 is FAIL; pairs 1 and 3 remain BLOCKED. Missing observations/performance reasons are retained for all pairs.

| Pilot | Implementation | Recorded workflow | Identity checks | Recorded cleanup |
| --- | --- | --- | --- | --- |
| 1 | java | PASS | PASS | PASS |
| 1 | rust | PASS | PASS | PASS |
| 2 | java | PASS | PASS | PASS |
| 2 | rust | FAIL | PASS | PASS |
| 3 | java | PASS | PASS | PASS |
| 3 | rust | PASS | PASS | PASS |

PASS means the named bounded observation only. Return codes, final run metadata and task statuses are checked together. Metadata task counts include nested tasks; they are not advertised as top-level step counts. Cleanup PASS means release tasks passed, not an independent Docker/port/resource-absence probe. Identity PASS means recorded build-metadata and image checks with preserved IDs, not a new live process inspection.

## Findings

- Pilot 1: both recorded workflows passed; one synchronous invocation matches exact status, input, content type and payload after executionId normalization. This does not establish full workflow parity.
- Pilot 2: Java passed. Rust failed threshold evaluation with 19 required metrics lacking usable data; the failure is retained despite successful load generation, identity, replica and cleanup steps. Both raw metrics snapshots and summaries are preserved. Missing measurements are not zero and no threshold was weakened.
- Pilot 3: only completed ledger entries are collected. A missing completion entry remains BLOCKED even if build or image-loading substeps passed. Earlier `k8s-*-candidate` receipts are compared as earlier candidate evidence, never mislabeled as baseline.
- Baseline Java pilots 1/2 report passed, but raw baseline HTTP invocation exchanges are absent. Baseline Rust pilots 1/2 failed on running build-metadata mismatch, so they cannot serve as equivalent successful baselines. No collected archived K8s baseline is present. Baseline parity remains BLOCKED.

## HTTP comparisons

| Comparison | Endpoint | Status |
| --- | --- | --- |
| v1-pilot1-java-rust | /v1/functions/word-stats-java:invoke | PASS |
| v1-pilot3-java-rust | /v1/functions/word-stats-java:invoke | PASS |
| v1-pilot3-java-rust | /v1/functions/k8s-sync-queue:invoke | PASS |
| baseline-to-v1-pilot1-java | /v1/functions/word-stats-java:invoke | BLOCKED |
| earlier-candidate-to-v1-pilot3-java | /v1/functions/word-stats-java:invoke | PASS |
| earlier-candidate-to-v1-pilot3-java | /v1/functions/k8s-sync-queue:invoke | PASS |
| baseline-to-v1-pilot1-rust | /v1/functions/word-stats-java:invoke | BLOCKED |
| earlier-candidate-to-v1-pilot3-rust | /v1/functions/word-stats-java:invoke | PASS |
| earlier-candidate-to-v1-pilot3-rust | /v1/functions/k8s-sync-queue:invoke | PASS |
| v1-pilot2-java-rust-load-invocations | k6 traffic | BLOCKED |

Raw request/status/payload differences are retained as FAIL. Missing or ambiguous exchanges are BLOCKED; this summary does not invent a lossless parser for uncaptured k6 traffic. Non-invocation HTTP traces are preserved but not promoted into complete API parity.

## Evidence and reproduction

[Machine-readable summary](checkpoint-v1-pilot-summary.json) includes full errors, exact image/build identities, release observations, HTTP contracts, file manifests, baseline limits and the SHA-256-bound raw sequencer snapshot. The authoritative `final-pilot-executions.json` was read only. New pilot2/3 collections use the existing collector; each original-byte manifest entry was verified after gzip decompression. Raw workflow logs are separately gzipped with uncompressed hashes. No selected kubeconfig, staged source tree or credentials were collected.

Collector commands, only after the corresponding sequencer completion and terminal run metadata:

```bash
.venv/bin/python scripts/evolution-collect-evidence.py \
  /tmp/nanolab-evolution-final-pilot-2-java \
  docs/testing/evolution-20261223/evidence/checkpoint-v1-pilot2-java
# Use the matching pilot/implementation for other completed rows.
# Existing evidence targets are intentionally not overwritten.
```

[Standalone CLI replay recipe](checkpoint-v1-standalone-replay.md) is prepared and syntax-checked only. It must wait for released ports and a coordinator-selected installed candidate. Existing CLI captures retain their earlier checkpoint scope.

No new unit-test abstraction or full suite was introduced for this evidence assembly. Verification consists of all manifest SHA-256 checks, terminal-status consistency, independent recorded HTTP decoding and shell syntax checking. Production, frozen sidecars, metrics, live infrastructure and remote services were untouched.

## V1 completion update

All six v1 runs now have authoritative terminal rows: **5 recorded workflow PASS,
1 FAIL** (Rust pilot 2). Rust pilot 3 completed successfully; its identity and
release checks passed. Both Kubernetes invocation exchanges match Java/Rust and
the corresponding earlier candidate captures. Strict full-workflow pair 2 is **FAIL** because of the observed violation;
pairs 1 and 3 remain **BLOCKED** for missing complete observations/performance.
These gaps remain attached to all pairs, including the failed pair. Verified **146 original-byte manifest entries** across all six runs.
