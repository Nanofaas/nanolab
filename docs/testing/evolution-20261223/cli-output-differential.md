# Recorded CLI output differential, version 1

Four completed recorded runs are retained in `evidence/cli-{baseline,final}-{java,rust}`.
Each contains 18 CLI command occurrences within the operator-reported 19-step
successful workflow. Workflow success is not differential equivalence. This is a
retrospective capture and bounded comparison, not a complete parity or performance
claim. It does not update the pilot ledger, runtime matrix, metrics or traceability
source hashes.

| Comparison | Matching outputs | Different outputs | Strict rows PASS / FAIL |
| --- | ---: | ---: | ---: |
| [Baseline → final Java](cli-output-baseline-final-java.json) | 15 | 3 | 9 / 9 |
| [Baseline → final Rust](cli-output-baseline-final-rust.json) | 15 | 3 | 9 / 9 |
| [Baseline Java ↔ Rust](cli-output-baseline-java-rust.json) | 14 | 4 | 8 / 10 |
| [Final Java ↔ Rust](cli-output-final-java-rust.json) | 14 | 4 | 8 / 10 |

All four comparisons are **FAIL** under the versioned normalization policy. Output
status compares return code, stdout and stderr. Strict row status also compares
argv; absent input-file bytes are separately BLOCKED even when a difference gives
the overall row FAIL. Matching nonzero return codes are legitimate comparisons of
expected error behavior, not successful CLI operations.

## Findings and unresolved evidence

- Occurrence 9, config patch: `changeId` differs in every comparison. It is not
  executionId or an explicitly identified generated run ID, so it remains FAIL.
- Occurrences 12 and 17, function get: `deploymentObjects.invocationTargetInstance`
  differs in every comparison. No blanket UUID normalization is applied.
- Those function-get responses additionally contain
  `deploymentObjects.containerRuntimeAdapter: "docker"` on Rust, absent on Java.
  Missing and null remain distinct.
- Occurrence 5, OpenAPI: Java emits YAML and Rust JSON. The report records that
  format difference separately and compares typed content. Both cross-implementation
  comparisons retain 114 content differences, primarily descriptions, plus the API
  title, PATCH summary, a deployment-backend example and `x-nanofaas-m1` / `m2`
  extensions. These are contract-output differences; this comparison does not infer
  runtime support from descriptions. Baseline → final contracts match per implementation.
- Seven occurrences per run (2, 7, 8, 9, 11, 15, 16) reference temporary `--file`
  paths. The recorder did not capture their contents and the files are gone. Paths
  differ and remain visible; input-byte equivalence is BLOCKED. Outputs alone do
  not prove equivalent requests. Inline invocation `--data` is retained and compared.
- Invocation occurrence 10 matches across all four comparisons after only top-level
  executionId normalization. This is one recorded invocation per run, not exhaustive
  invocation parity. Exit status and stderr match for all aligned occurrences.

## Provenance and storage

For each source `/tmp/nanolab-evolution-cli-<phase>-<impl>-recorded/cli`, the collector
writes `order-receipt.json` **before copying any raw file**, ordered by original JSON
`st_mtime_ns`. Ties, orphan files and unexpected counts are rejected. The receipt
retains original filenames, nanosecond mtimes, lengths and SHA-256 values. Repeated
operations remain separate chronological occurrences; filenames are not operation
identities. Comparison aligns ordinals and retains argv mismatches and missing/extra
occurrences as failures.

Each `manifest.json` records both original and stored hashes and lengths for all 54
raw files. All metadata/stdout/stderr are deterministic gzip streams (`mtime=0`);
compression preserves original EOF, whitespace and empty bytes. These manifests
are this task's separate lossless-storage receipts. No shared compression receipt
was edited. Four raw process-identity JSON files are copied separately as
`process-identity.json.gz`, with original-byte hashes bound into each order receipt.
The baseline Rust source is specifically
`baseline-cli-rust-recorded-process-identity.json`, not the older unrecorded identity.
The comparator verifies manifests and receipt hashes before interpretation. These
are integrity records, not signed attestations or new live process verification.

The operator confirms the four runs used the same artifact bytes, official Java
client, function image, exported profiles and unset source-root environment. The
recorded identity documents and classpath/image outputs are preserved. Distribution
reports at run time lived beneath temporary platform checkout/build directories;
these four runs **do not prove physical separation from a checkout**. The subsequently
copied standalone distributions are recorded independently in
[standalone-distributions.json](standalone-distributions.json). Planned source-free
checks are separate evidence and are not prerequisites for retaining this comparison.
The staged classpath jars were already removed when collected, so this comparator
does not independently hash those original client bytes. No commands were replayed,
ports contacted, infrastructure modified, or external product source inspected.

## Normalization and reproduction

`scripts/evolution-cli-output.py` version 1 permits only:

1. The exact captured workspace prefix, and its
   `runs/cli-distribution-<32hex>` generated run directory.
2. Valid UUIDs at top-level invocation `executionId`.
3. ISO UTC timestamps at top-level config-patch `appliedAt`.
4. Semantic JSON object ordering, including inline `--data`; typed OpenAPI YAML/JSON
   decoding only for the explicit contract operation. Arrays retain order; duplicate
   keys and non-finite numbers are rejected. JSON formatting is not a text contract;
   raw bytes remain available. Plain text retains EOF and whitespace.

No arbitrary UUID, temporary input filename, port, nested payload field, error,
status, numeric value or schema-field normalization is allowed. Report headers
include the comparator's exact source SHA-256. A changed policy requires review and
regeneration of reports; frozen captures are not rewritten. Existing differing
capture bytes cannot be overwritten by the collector.

From the repository root, one capture and comparison can be reproduced with:

```bash
.venv/bin/python scripts/evolution-cli-output.py capture \
  /tmp/nanolab-evolution-cli-baseline-java-recorded/cli \
  docs/testing/evolution-20261223/evidence/cli-baseline-java \
  docs/testing/evolution-20261223/baseline-cli-java-process-identity.json --expected 18
.venv/bin/python scripts/evolution-cli-output.py compare \
  docs/testing/evolution-20261223/evidence/cli-baseline-java \
  docs/testing/evolution-20261223/evidence/cli-final-java \
  /tmp/cli-output-baseline-final-java.json
env -u NANOFAAS_ROOT .venv/bin/pytest -c packages/nanolab/pyproject.toml \
  packages/nanolab/tests/test_evolution_cli_output.py --no-cov -q
.venv/bin/ruff check --config packages/nanolab/pyproject.toml \
  scripts/evolution-cli-output.py packages/nanolab/tests/test_evolution_cli_output.py
```

The CLI comparison command's exit code reports report-generation success; use the
JSON `status` for differential results. Captures can be read entirely from the
repository without the original temporary directories. The focused suite passed
**22 tests** ([log](cli-output-tests.log)), including all four byte-for-byte report
reproductions, chronology-before-copy, lossless storage and negatives for payload,
status, missing/null/type differences, duplicate JSON keys, extra/missing occurrences,
unknown files, ambiguous chronology, tampering and forbidden normalization. Ruff
lint and formatting passed. No full suite or infrastructure test was run for this task.
