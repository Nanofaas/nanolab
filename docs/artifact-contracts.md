# Packaged function and watchdog contracts

Use a Linux Docker host with Buildx, Git, JDK 25, Go, Cargo, Python and npm.
Match Node to the functions catalog's `.node-version` for SDK archive integrity.
The host prepares dependencies before the isolated image builds.

```sh
export NANOFAAS_ROOT=/path/to/nanofaas-control-plane-java
export NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions
git -C "$NANOFAAS_FUNCTIONS_ROOT" submodule update --init .nanofaas/sdk
nanolab plan artifact-contract-smoke-container.yaml
nanolab run artifact-contract-smoke-container.yaml --run-dir /tmp/contracts-smoke
nanolab run artifact-contract-container.yaml --run-dir /tmp/contracts-full
```

Every run requires a fresh directory and a native amd64 or arm64 host. Planning
reads the catalog and independent correctness corpus, and acquires no Docker
resources. The smoke preset selects word-stats; the full preset selects
word-stats, json-transform, roman-numeral and qr-code. To narrow a run, copy the
preset and select a family or catalog key in `functions`. Every selected
implementation retains all its image flavors and all its corpus cases. The
qualification marker identifies the exact subset; a subset does not qualify the
full catalog.

The CI-pinned catalog produces 31 full-preset cells, 137 HTTP invocations and 18
fresh bash one-shot containers. All HTTP invocations (SDK 0.25.0 and warm Bash)
require zero callbacks.
Bash one-shot invocations require exit 0 and exactly one callback. The expected totals are derived from
frozen source, rather than these illustrative numbers. Outputs and status codes
are checked against the independent correctness corpus; example payload
expectations are checked for consistency and never become the oracle.
Both family and runtime-specific payloads must agree with the independent
body and integer `expectedStatusCode` (default 200). A 400 or 422 error
example therefore needs an explicit status even when its JSON body matches.
QR checks cover PNG structure, dimensions, content type, encoding and payload
bytes on the applicable transport. They do not decode the QR text.

The workflow freezes tracked source and the selected scenario, builds one image
at a time with the existing Bake planner, and uses a private Buildx builder,
network and callback helper. It preserves each packaged entrypoint and command, verifies
actual image/container IDs, and verifies ELF architecture and SHA-256 for Java
native executables. No ports are published and no images are pushed. Its
16 GiB/four-CPU builder limits are inspected on the actual builder container.

Default budgets are 2700 seconds per build, 60 seconds for readiness, 30 seconds
per HTTP exchange, 15 seconds for callbacks and two seconds of quiet after
runtime shutdown. A message must be smaller than 2 MiB; diagnostics must be
smaller than 8 MiB. Capture retains fewer than 1000 records and less than 32 MiB
of bodies. Reaching a bound fails qualification. These budgets can be changed in
the explicit `contract` block of a copied preset.

After a recorded task failure, [resume](../README.md#resume-an-interrupted-scenario)
starts a complete new attempt in a separate directory. It never combines cases
from different runs or reuses a qualification.

`--keep`, `--teardown`, task selection, external endpoints, release
settings, remote providers, Kubernetes and containerd are unsupported. A failed
run keeps its evidence and exits nonzero. Resource cleanup checks owner labels
and recorded identities, preserves replacements, and independently checks
absence after removal.

The run directory contains frozen `inputs/`, `matrix.json`, exact `images/` and
`containers/` observations, bounded `commands/` and runtime logs, `capture/` raw
callback records, per-case `cases/` receipts and `case-index.json`, `ownership/`,
`identity-bindings/`, and `cleanup/`. `qualification.json` is published atomically
without replacement only after the complete case matrix passes, the final
post-shutdown callback audit passes, every resource release finishes, and an
independent cleanup check succeeds. Missing, changed or failed case evidence
cannot produce a marker. The marker retains source/corpus identities, selected
cells, case hashes, derived counts and cleanup evidence. It is an operational
qualification receipt, not a tamper-proof signature.

Other families, fixtures, service images, cross-architecture execution and
watchdog FILE/HTTP supervision remain outside this workflow. Control-plane,
Kubernetes lifecycle and CLI parity are separate validation gates.

## Core API conformance

The platform owns the HTTP expectations and report format in
`scripts/core_contract.py`. Use a trusted platform checkout containing the
pilot, pinned to a reviewed revision. A separate disposable server must already
be running. The pilot registers, invokes and deletes a function on that server.

```sh
nanolab conformance --platform-root "$NANOFAAS_PLATFORM_ROOT" \
  --base-url http://127.0.0.1:8080 --target-revision "$SERVER_SHA" \
  --output "$RUN_DIR/core-java.json"
```

Set `SERVER_SHA` to the full server commit, and choose a new output file in an
existing directory. Run against Rust with its own SHA and output. For a server
outside the local network namespace, supply `--upstream-url` pointing to an
echo implementation reachable from that server, following the platform
script's response contract. NanoLab forwards the arguments and exit status.
The same script runs independently with Python using the same options except
`--platform-root`. This pilot is opt-in and does not build or start a server.

Platform maintainers review expectations with the Java and Rust owners.
The platform's profile matrix runs the same cases against the two servers.
NanoLab verifies the integration against the platform commit pinned in
`.github/workflows/ci.yml`. With `NANOFAAS_PLATFORM_ROOT` pointing to that
trusted checkout, the source contract test runs the script both directly and
through the CLI. For both BOM revisions it injects an unavailable endpoint
on loopback and checks that the two failed verdicts agree byte for byte,
including the target revision and the runner digest. This tests delegation
only. A positive server qualification needs the corresponding live target.

## Native CLI qualification

Set `NANOFAAS_ROOT` to the platform checkout containing `bom.yaml` and the Helm
chart. Set `NANOFAAS_JAVA_ROOT` to a clean Java checkout at `sources.java.rev`
and `NANOFAAS_FUNCTIONS_ROOT` to the matching functions catalog. NanoLab stages
the CLI separately and checks its revision and version before building it.

Use `cli-contract-k8s-native-parity.yaml` on a disposable Linux Kubernetes
environment for the installed JVM and native CLI comparison. Its required
operations include registration, list/get, update, replica changes, invocation,
control-plane inspection, config-file parsing and deletion. The package checks
reject runtime, serialization, traceback and panic diagnostics in bounded logs
even when a command exits successfully. Use `nanolab workflows` to list the
bundled scenarios and providers.

## Historical measurements

The previous installed ARM64 full preset qualifies on NanoFaaS candidate `84a8f0ce`:
all 27 cells and 137 cases pass, with 119 real artifact callbacks and verified
cleanup. This candidate fixes the missing AWT libraries and JNI metadata that
blocked Java QR native on `a234ea1`; its upstream fix is
[NanoFaaS PR #255](https://github.com/Nanofaas/nanofaas-control-plane-java/pull/255). The native CLI
fix in PR #253 and the existing NanoLab coverage deficit remain separate; see the
[installed execution evidence](archive/plans/2026-10-08-packaged-functions-watchdog-evidence.md).

Rust qualification on clean NanoFaaS main `b1aa7f65` covers four installed ARM64
images, 18 HTTP cases and 18 actual callbacks, with independently verified
cleanup. The shared NanoLab container build/register/load path also passes the
three original Rust k6 rows (39,868 requests, no errors). This does not requalify
the entire 31-cell preset or the generic validation workflow on newer upstream
container names. See [Rust integration evidence and source limitations](archive/plans/2026-10-09-rust-functions-evidence.md).
