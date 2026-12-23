# Final v3 obligation-status overlay

**Overall FAIL.** All **55 frozen IDs** remain present: **4 FAIL, 47 BLOCKED, 4 unchanged E2E exemptions**. The mandatory denominator remains **51**. No whole obligation is promoted to PASS from an exit code, aggregate tests or a scoped pilot.

The frozen matrix is historical discovery/verification state, not final execution results. This overlay supersedes its all-BLOCKED outcome view while preserving the original matrix bytes, IDs and contracts. Known in-contract violations dominate missing proof; gaps remain explicit even on failed rows.

## Known failures and precise mapping

- **workflow-loadtest:e2e — FAIL:** v3 Rust autoscaling fails 19 required metric queries. Java pilot success and Rust identity/cleanup success are scoped observations. Baseline Rust also failed the runtime-metadata precondition; it is not an equivalent successful baseline.
- **workflow-heap-analysis:e2e — FAIL:** baseline and v3 intended Java heap attempts fail because the build context escapes the bound workspace. Original run/measurement status remains INCONCLUSIVE; concrete failed tasks justify the obligation FAIL. V3 builder, registry and source-snapshot release tasks passed. Rust heap remains BLOCKED, never exempt.
- **workflow-validate:e2e — FAIL:** both intended baseline Java/Rust Kubernetes validations fail journal serialization (`Resource` is not JSON serializable). Running implementation identity is not proven by those failed attempts. V3 container/Kubernetes identity, lifecycle and cleanup observations pass narrowly; broader candidate variants remain BLOCKED. This preserves a baseline failure, not a claim that the repaired candidate regressed.
- **workflow-cli:e2e — FAIL:** the strict comparator retains unexplained output differences under the existing normalization policy. Missing temporary input bytes remain separately BLOCKED. These differential failures are **not all established normative platform defects**: differing generated IDs, contract representation/content and missing input proof require criterion-specific interpretation. Native Rust has workflow/identity evidence, not fabricated raw-output parity.

**source-and-distribution:e2e remains BLOCKED**, with scoped selection/identity successes. Its contract concerns selector restrictions, clean revision/component/architecture checks and read-only source access. Unrelated loadtest metrics, heap context and CLI output criteria do not automatically fail that row.

Historical red/green characterizations and aggregate v3 tests are retained as scoped evidence where present; they are not automatically attributed to the archived baseline or treated as complete branch/variant proof. The 307 discovery rows are not reclassified as mandatory runs.

## All frozen obligation IDs

| Obligation | Overlay / pair verdict | Baseline | Candidate |
| --- | --- | --- | --- |
| catalogue:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| doctor:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| scenario-entry:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| tui:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| provider-access:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| source-and-distribution:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| source-and-distribution:e2e | BLOCKED | BLOCKED | BLOCKED |
| external-http-cli:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| external-http-cli:e2e | BLOCKED | BLOCKED | BLOCKED |
| workflow-validate:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-validate:e2e | FAIL | FAIL | BLOCKED |
| workflow-cli:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-cli:e2e | FAIL | BLOCKED | FAIL |
| workflow-loadtest:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-loadtest:e2e | FAIL | FAIL | FAIL |
| workflow-offload:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-offload:e2e | BLOCKED | BLOCKED | BLOCKED |
| workflow-offload-loadtest:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-offload-loadtest:e2e | BLOCKED | BLOCKED | BLOCKED |
| workflow-contract:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-contract:e2e | BLOCKED | BLOCKED | BLOCKED |
| workflow-heap-analysis:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-heap-analysis:e2e | FAIL | FAIL | FAIL |
| workflow-idle-reactivation:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-idle-reactivation:e2e | BLOCKED | BLOCKED | BLOCKED |
| workflow-module-cost:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-module-cost:e2e | BLOCKED | BLOCKED | BLOCKED |
| workflow-soak:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-soak:e2e | EXEMPT-SOAK | EXEMPT-SOAK | EXEMPT-SOAK |
| workflow-one-shot-calibration:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-one-shot-calibration:e2e | EXEMPT-ONE-SHOT | EXEMPT-ONE-SHOT | EXEMPT-ONE-SHOT |
| workflow-one-shot-qualification:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-one-shot-qualification:e2e | EXEMPT-ONE-SHOT | EXEMPT-ONE-SHOT | EXEMPT-ONE-SHOT |
| workflow-one-shot-experiment:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| workflow-one-shot-experiment:e2e | EXEMPT-ONE-SHOT | EXEMPT-ONE-SHOT | EXEMPT-ONE-SHOT |
| runtime-comparison:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| runtime-comparison:e2e | BLOCKED | BLOCKED | BLOCKED |
| compare:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| compare:e2e | BLOCKED | BLOCKED | BLOCKED |
| compare-report:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| calibrate-groups:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| calibrate-run:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| calibrate-run:e2e | BLOCKED | BLOCKED | BLOCKED |
| calibrate-azure:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| calibrate-analyze:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| soak-evaluate:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| conformance:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| release-groups:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| release-profile:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| release-profile:e2e | BLOCKED | BLOCKED | BLOCKED |
| release-prepare:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| python-compatibility:unit-plan | BLOCKED | BLOCKED | BLOCKED |
| ci-entrypoints:definition-contract | BLOCKED | BLOCKED | BLOCKED |
| common-runner-experiment-boundary:definition-contract | BLOCKED | BLOCKED | BLOCKED |
| quality-module-entrypoint:definition-contract | BLOCKED | BLOCKED | BLOCKED |

## Evidence and bounds

[Machine-readable overlay](final-v3-obligation-status.json) contains every original ID, the unchanged success criteria, per-phase/per-implementation statuses, scoped observations, pair verdicts, missing-proof reasons and original-byte evidence hashes. One-shot/soak exemptions apply only to their four E2E IDs; associated offline/unit/plan obligations remain mandatory.

The completed v3 heap was collected with the existing collector into `evidence/heap-java-final-v3-failed`: five allowlisted artifacts, original-byte SHA-256 verified after gzip decompression. The collector intentionally does not copy staged source, kubeconfigs or arbitrary build logs. Its final metadata, journal, terminal record, measurement verdict and helper-image receipt are retained.

Nine independent container/namespace/owned-process absence observations remain narrow evidence, not an exhaustive historical resource inventory. Successful release tasks do not repair failed operations or provide missing measurements/performance proof.

Validation was lightweight data inspection: exact ID set/order, 55/51/4 counts, unchanged exemptions, failure precedence, heap Rust BLOCKED, source/distribution mapping and frozen matrix SHA. No heavy tests, source changes, frozen-sidecar mutation, runtime port operations or remote actions were performed.
