# V3 pilot summary

Overall **FAIL** for strict full-workflow parity. Known failures dominate missing proof; missing observations/performance remain BLOCKED separately. Each PASS/FAIL below refers only to the named recorded observation. HTTP or cleanup success does not establish complete pair conformance.

| Pilot | Implementation | Workflow | Identity | Recorded cleanup |
| --- | --- | --- | --- | --- |
| 1 | java | PASS | PASS | PASS |
| 1 | rust | PASS | PASS | PASS |
| 2 | java | PASS | PASS | PASS |
| 2 | rust | FAIL | PASS | PASS |
| 3 | java | PASS | PASS | PASS |
| 3 | rust | PASS | PASS | PASS |

## Observations

Workflow status combines the authoritative completed ledger row, terminal run metadata and final task states. Task counts in JSON include nested records. Identity status reflects recorded recipe build/image checks and exact image IDs, not a fresh live process probe. Cleanup status reflects release-task completion. The independent receipt checks only the four recorded control-plane container IDs; other resources remain BLOCKED.

Pilot 2 rust **FAIL**: required queries with no usable data (19): 'process_uptime_seconds' returned no data; 'replica_snapshot_entries' returned no data; 'replica_snapshot_observation_age_seconds_max' returned no data; 'replica_snapshot_refresh_queue_depth' returned no data; 'replica_snapshot_refresh_active' returned no data; 'replica_snapshot_refresh_rejected_total' returned no data; 'replica_snapshot_refresh_failed_total' returned no data; 'replica_snapshot_refresh_count' returned no data; 'replica_snapshot_refresh_sum' returned no data; 'process_cpu_usage' returned no data; 'jvm_heap_used_bytes' returned no data; 'netty_connections_active' returned no data; 'netty_connections' returned no data; 'netty_eventloop_pending' returned no data; 'netty_eventloop_pending_per_loop' returned no data; 'jvm_threads_live' returned no data; 'jvm_threads_runnable' returned no data; 'http_server_ok_count' returned no data; 'http_server_ok_sum' returned no data - snapshot kept at /tmp/nanolab-evolution-final-v3-pilot-2-rust/runs/recipe-4a8b7d0c904c4913a500a590dfdec24e/metrics/prometheus-snapshot.json

## Scoped HTTP comparisons

| Comparison | Endpoint | Status |
| --- | --- | --- |
| v3-pilot1-java-rust | /v1/functions/word-stats-java:invoke | PASS |
| v1-to-v3-pilot1-java | /v1/functions/word-stats-java:invoke | PASS |
| v1-to-v3-pilot1-rust | /v1/functions/word-stats-java:invoke | PASS |
| v3-pilot3-java-rust | /v1/functions/word-stats-java:invoke | PASS |
| v3-pilot3-java-rust | /v1/functions/k8s-sync-queue:invoke | PASS |
| v1-to-v3-pilot3-java | /v1/functions/word-stats-java:invoke | PASS |
| v1-to-v3-pilot3-java | /v1/functions/k8s-sync-queue:invoke | PASS |
| v1-to-v3-pilot3-rust | /v1/functions/word-stats-java:invoke | PASS |
| v1-to-v3-pilot3-rust | /v1/functions/k8s-sync-queue:invoke | PASS |
| baseline-to-v3-pilot1-java | /v1/functions/word-stats-java:invoke | BLOCKED |
| baseline-to-v3-pilot1-rust | /v1/functions/word-stats-java:invoke | BLOCKED |
| v3-pilot2-java-rust-load-invocations | k6 traffic | BLOCKED |

The decoder compares request bytes, return code, HTTP status, content type, execution-header presence and the full JSON payload. Only top-level executionId is normalized after checking header/body agreement; JSON object key order is semantic. Missing/ambiguous raw exchanges are BLOCKED; differing decoded contracts are FAIL. Non-invocation traces are preserved but not interpreted as full API conformance. k6 aggregate samples cannot replace raw invocation or performance evidence.

## Baseline and checkpoint limits

Baseline Java pilots 1/2 have retained run receipts but lack raw invocation exchanges. Baseline Rust pilots 1/2 failed on running metadata mismatch; they are not equivalent successful baselines. No collected archived K8s baseline is present. V1 comparisons are explicitly comparisons with that earlier candidate, not baseline. Strict pairs with observed failures are FAIL. Other pairs remain BLOCKED for missing observations/performance even when both recorded workflows pass. Missing-proof reasons remain attached to failed pairs; all pairs stay in the denominator.

## Evidence

[JSON summary](final-v3-pilot-summary.json) includes the exact gzip-frozen ledger snapshot, identities, image IDs, release records, full errors, baseline observations, HTTP contracts, checkpoint references and manifest hashes. Collection uses `scripts/evolution-collect-evidence.py` only after a completed ledger entry and terminal run metadata. Targets `evidence/final-v3-pilot{1,2,3}-{java,rust}` are never overwritten. Original bytes, EOF and whitespace are preserved by gzip and SHA-256 manifests. Kubeconfigs, credentials and staged sources are excluded. Raw workflow logs have separate original/stored hashes.

Verified **146 original-byte manifest entries** across **6 completed runs**. No production/source/test/frozen-sidecar edits, runtime probes or remote writes were made. The coordinator's live sequencer remains read-only. Pending rows will be updated only after completion appears.

## Independent container absence

Receipt status **PASS** for the four recorded Compose control-plane container IDs. Each ID is checked against its captured compose-ps receipt and the provided inspect result (return code 1 plus the matching No such container message). The provided receipt is hash-bound in JSON; no new Docker probe was run. Function containers, registries, namespaces, processes and other resources are outside this narrow receipt. Their missing proof remains explicit and does not mask the known pilot 2 failure.

## Independent resource-absence receipt

[final-v3-resource-absence.json](final-v3-resource-absence.json) records **9 PASS**:
four exact recorded control-plane container IDs absent, two exact Kubernetes
namespace names absent, and no owned CLI server artifact running at each of three
recorded PIDs. IDs/names/PIDs were matched offline to the captured receipts. The
provided receipt is preserved byte-for-byte in a gzip snapshot and SHA-bound in
this summary; no new runtime probe was executed. This is not exhaustive historical
resource, image/registry or port absence. Remaining proof gaps stay explicit, and
known workflow/output failures continue to dominate aggregate status.
