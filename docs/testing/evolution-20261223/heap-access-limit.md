# Heap-analysis access limit

This is a pre-existing NanoLab adapter failure, **not an established NanoFaaS
platform defect**. No platform, plugin, SDK or function source was changed.

The first baseline attempt used the platform root and failed to locate
`tools/native-java/Dockerfile`. That is a harness setup error. The second uses
Java revision `2c387a4ba35fe839010838392d3b55911f35ba64` as `NANOFAAS_ROOT`, the
functions revision and SDK root recorded in `protocol.md`, and the unmodified
`memory-heap-analysis-control-plane-container.yaml` preset. It successfully
builds its diagnostic helper and JVM control-plane image, then fails during
function preparation with `ValueError: build context escapes the bound workspace`.
The builder and registry acquired by the run are released.

Evidence: `baseline-heap-java-product-root.log` and
`evidence/heap-java-baseline-failed/`. NanoLab's measurement verdict is
INCONCLUSIVE; this goal records the observed adapter violation as **FAIL**.
The full JVM diagnostic path did not execute. There is no duration exemption.

The guard is in `tasks/soak/build_observation.py`; the legacy image preparation
path captures the Java repository while the corresponding function catalog is
in a separate checkout. Its external build context is rejected. Do not remove
or relax the containment guard. A future correction must freeze the matching
function/SDK inputs into owned build workspaces or reuse a verified official
recipe path, with provenance and escape-negative tests. That is not demonstrated
by the current three pilot refactors, so no unverified generalization is applied.

A component test supplies a discovered Rust target to the real heap session.
It verifies explicit rejection before creating a JVM diagnostic helper and safe
session close. `heap-components-and-rust-diagnostic.log`: 123 passed. This is
fixture-level diagnostic evidence, not execution against a live Rust server and
not Java/Rust heap parity. The mandatory pair remains incomplete.

The final installed candidate was replayed from `/tmp` with the same Java,
functions and SDK roots. `final-heap-java.log` reproduces the same containment
failure before deployment, after building the helper and JVM image; cleanup
passes. Candidate evidence is `evidence/heap-java-final-failed/`, with lossless
gzip storage and hashes of the original bytes. Baseline/candidate JVM are FAIL
for this adapter contract; the full Rust/JVM pair remains incomplete.
