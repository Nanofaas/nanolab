# Standalone CLI differential follow-up

Runtime execution is now **complete**, including the latest installed-wheel pair
from `/tmp` with `PYTHONPATH` unset. See [final results](cli-results.md). The user
authorized Docker-assigned loopback ports after the initial scheduling hold.
Historical attempts and verdicts are preserved.

## Implementation and RED/GREEN evidence

The existing `scripts/evolution-record-java-cli.py` keeps its default argv/status
schema, original subprocess lifetime, exit code and output-stream behavior.
`NANOLAB_CLI_CAPTURE_INPUTS=1` opts into a helper loaded relative to the recorder's
resolved path. A temporary `bin/java` should symlink to the existing recorder so
that helper resolution remains correct; do not copy a second wrapper implementation.

The helper `scripts/evolution-cli-inputs.py` writes original input bytes and a
SHA-256/length/argv-position receipt **before subprocess.run**. It supports both
`--file path` and `--file=path`. The completed command metadata hashes its input
receipt. A child process that verifies the receipt then deletes the source file
provided the initial RED: the old recorder printed `MISSING`. See [red log](cli-red.log).
A second RED caught duplicate-key concealment before its rejection was implemented
([log](cli-secret-red.log)).

Raw retention is restricted to reviewed, secret-free fixture shapes:

- Runtime configuration: exactly `rateMaxPerSecond: 999999` or `-1`.
- Function patch: exactly concurrency 3, timeoutMs 9000 and maxRetries 1,
  including the exact generated YAML byte fixture confirmed by the runtime RED.
- Function manifest: `word-stats-java`, a SHA-256 image ID, executionMode DEPLOYMENT,
  timeoutMs 5000, concurrency 2, queueSize 20/21 and maxRetries 3.

Unknown fields, environment maps, credential fields and duplicate JSON keys are
rejected before bytes are retained. The source fixture generators were inspected;
no secret-bearing input fields occur in these fixtures. This is a fixture recorder,
not a generic secret detector for arbitrary command lines.

`scripts/evolution-cli-followup.py` captures all raw files using gzip, freezes the
original command JSON mtime chronology before copying, and checks raw hashes and
every input binding before comparison. Only identical retained input hashes can
establish file-input equivalence across temporary paths. Original argv differences
remain separately reported. Every output difference remains a difference; generated
IDs and OpenAPI annotations are classified, not stripped. Exact left/right values,
including missing versus null, are retained without preview truncation.

Pre-launch receipts close the recorder's missing-file evidence mechanism for **new
runs**. They cannot retroactively repair historical captures or prove the absence
of a later external TOCTOU mutation. The completed runs now establish this prospective input evidence; the final
results separately identify the later installed-wheel candidate pair.

## Exact historical difference classification

[Machine-readable differences](cli-historical-differences.json) preserve full values
and the historical FAIL verdicts:

| Comparison | Differences retained |
| --- | --- |
| Baseline Java → v3 Java | 3 UUID-field differences: changeId and two deployment instance IDs |
| Baseline Rust → v3 Rust | Same three field-level UUID differences |
| v3 Java ↔ Rust | 111 OpenAPI documentation/title/summary differences, 1 example difference, 2 vendor-extension differences, 3 UUID-field differences, 2 extra-field differences |

Java's OpenAPI YAML and Rust's JSON are compared using the existing typed decoder;
format information remains recorded. The two extra fields are the function-get
`deploymentObjects.containerRuntimeAdapter` presence differences. UUID-shaped
values in these exact fields are classified as run-varying identifiers, **not**
normalized or declared harmless. No normative platform defect is inferred merely
from documentation, representation, generated values or missing historical inputs.

## Preservation and original runtime plan (completed; final installation supersedes snapshot)

The original recorder bytes are losslessly saved in `cli-recorder-before.py.gz`;
its hash/reference review is in [cli-recorder-history.json](cli-recorder-history.json).
No reference to its original SHA was found in the prior root JSON/gzip snapshots.
A prior replay document references the recorder path; the default interface remains
compatible. Historical captures, comparator, reports, matrices and traceability
receipts were not rewritten.

Adapt the existing `/tmp/nanolab-evolution-final-v3-distributions.py` sequencer into
new `/tmp/nanolab-evolution-cli-followup-*` workspaces. Use the existing standalone
Java/Rust reports and exported profiles, the official Java client against both
servers, and the existing live process-identity observer. Run baseline Java/Rust
and current-candidate Java/Rust sequentially. Baseline NanoLab code is available in
its retrospective archive; it must stay read-only, including no pycache writes.

The old installed-v3 NanoLab differs from current source in 11 production files
(metrics/loadtest/contract/soak/recipe work). Do **not** label another run of that
old installation as the current candidate. The follow-up must record the exact
current candidate code provenance and use an isolated snapshot/current environment
without changing production or external source. Both phases can share the same
existing locked dependency environment, with that limitation explicitly reported.

Before each run: verify available fixed ports, no conflicting owned function
containers, local availability of the exact function image, standalone report
hashes and the permitted port scope. Never pull/build images or use paid/remote
resources for this follow-up. Record actual owned server identity while running;
afterward verify its absence, owned container cleanup and release of its fixed
ports without touching heap resources. Freeze raw order before collection.

## Focused validation

```bash
env -u NANOFAAS_ROOT .venv/bin/pytest -c packages/nanolab/pyproject.toml \
  packages/nanolab/tests/test_evolution_cli_followup.py \
  packages/nanolab/tests/test_evolution_cli_output.py --no-cov -q
.venv/bin/ruff check --config packages/nanolab/pyproject.toml \
  scripts/evolution-record-java-cli.py scripts/evolution-cli-inputs.py \
  scripts/evolution-cli-followup.py packages/nanolab/tests/test_evolution_cli_followup.py
```

The focused suite covers pre-launch preservation, unchanged default interface,
exact input binding, changed bytes, missing evidence, tampering, duplicate-key
retention rejection and exact unsuppressed output classification. No runtime or
complete parity PASS is inferred from these offline tests.
