# V3 CLI recorded-output summary

Strict aggregate **FAIL**. Known differences dominate missing proof. Successful workflow steps do not establish output parity; native Rust has no fabricated wrapper output.

| Server | Client | Recorded workflow | Identity | Raw capture |
| --- | --- | --- | --- | --- |
| java | java (ledger: java) | PASS (19 passed log entries) | PASS | PASS |
| rust | java (ledger: rust) | PASS (19 passed log entries) | PASS | PASS |
| rust | rust-native (ledger: rust-native-cli) | PASS (19 passed log entries) | PASS | BLOCKED |

| Comparison | Output counts | Strict rows | Status |
| --- | --- | --- | --- |
| baseline-final-v3-java | {'PASS': 15, 'FAIL': 3} | {'PASS': 9, 'FAIL': 9} | FAIL |
| baseline-final-v3-rust | {'PASS': 15, 'FAIL': 3} | {'PASS': 9, 'FAIL': 9} | FAIL |
| final-v3-java-rust | {'PASS': 14, 'FAIL': 4} | {'PASS': 8, 'FAIL': 10} | FAIL |
| v1-final-v3-java | {'PASS': 15, 'FAIL': 3} | {'PASS': 9, 'FAIL': 9} | FAIL |
| v1-final-v3-rust | {'PASS': 15, 'FAIL': 3} | {'PASS': 9, 'FAIL': 9} | FAIL |

The reports preserve differing temporary input paths, config `changeId`, deployment instance IDs and contract fields. Seven commands per Java-client capture reference temporary `--file` inputs whose bytes are absent; that proof remains BLOCKED even where strict rows already FAIL. Only the existing versioned workspace/run-prefix, top-level invocation executionId, config-patch timestamp and semantic JSON/OpenAPI rules are applied. YAML/JSON contract format differences remain recorded.

Each completed Java-client run has 18 command metadata/stdout/stderr triples, ordered by original metadata mtime_ns, captured with `scripts/evolution-cli-output.py`. Frozen order receipts precede raw copying; manifests validate original and gzip bytes. Comparison JSON is reproduced twice and byte-compared. No command was replayed by this collector.

Native Rust client observations, when present, are limited to recorded workflow test results and process identity. Missing raw stdout/stderr is BLOCKED; the Java client against the Rust server is a separate observation and cannot stand in for native-client output.

[Machine-readable summary](final-v3-cli-output-summary.json) includes raw ledger/log/identity hashes and links to all comparison reports. These runs point to standalone distribution artifacts with source environment unset according to the sequencer; their process identity receipts preserve actual server artifact hashes. No frozen traceability, production, tests, ports or infrastructure were changed.

## Independent resource-absence receipt

[final-v3-resource-absence.json](final-v3-resource-absence.json) records **9 PASS**:
four exact recorded control-plane container IDs absent, two exact Kubernetes
namespace names absent, and no owned CLI server artifact running at each of three
recorded PIDs. IDs/names/PIDs were matched offline to the captured receipts. The
provided receipt is preserved byte-for-byte in a gzip snapshot and SHA-bound in
this summary; no new runtime probe was executed. This is not exhaustive historical
resource, image/registry or port absence. Remaining proof gaps stay explicit, and
known workflow/output failures continue to dominate aggregate status.
