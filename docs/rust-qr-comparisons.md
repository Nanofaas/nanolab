# Rust QR comparisons

The two Rust presets use NanoLab's `compare` command, preparation, cell
receipts, resume checks and reports. Both select the Rust control plane from
the platform's `bom.yaml`. The first recipe publishes `qr-code-rust` once.
The other builds reuse that function image. No JVM, GraalVM or third-party
baseline is built by either matrix.

| Rust preset | Reference scenario | Control plane compositions |
|---|---|---|
| `experiment-01-rust.yaml` | `experiment-01.yaml` | Kubernetes provider and build metadata, with and without the async queue |
| `experiment-02-rust.yaml` | `experiment-02-pilot.yaml` | P0 with an external function, P1 with the Docker provider and async queue |

Both use the same QR payload, warm-up, 25/50/100/200 requests per second
for 60 seconds each, concurrency 2, queue size 200 where applicable,
generator settings, request timeout and drain as their respective references.
Each matrix has four cells per repetition. The default is three repetitions.

## Builds

The standard `rust` control plane uses Cargo's release profile. The
`rust-optimized` control plane adds `CARGO_PROFILE_RELEASE_LTO=fat` and
`CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1`. Both retain the same instruction-set
target and panic semantics. The manifest records the requested flags under
`profiles.<key>.options.cargoEnv`. Preparation records the server executable
checksum for each build and refuses identical binaries for paired compositions.
The checksums detect duplicate artifacts but cannot establish which flags the
compiler honored. The normal publication and running-image checks still apply.

## Running a campaign

Set `NANOFAAS_ROOT` to the clean platform checkout with the BOM, Gradle
wrapper and Helm chart. Use the same platform revision, function and SDK
pins, region, machine sizes and OS image as the reference measurements.
Prepare two environment files from the bundled
`environments/azure-comparison-spot.yaml.example`. Give the stack and load
generator distinct names for each campaign. The Kubernetes and Docker
experiments require separate clean stacks. Each environment needs Azure
Spot priority, an operator CIDR and the stack and loadgen roles.

```bash
./nanolab.sh compare experiment-01-rust.yaml --environment /path/azure-01.yaml --run-dir runs/experiment-01-rust
./nanolab.sh compare experiment-02-rust.yaml --environment /path/azure-02.yaml --run-dir runs/experiment-02-rust
```

These commands provision billable machines. As with the Java comparisons,
the VMs are retained for resume. Remove the dedicated machines with the
provider after collecting evidence. Reuse the same arguments and directory
to resume on the same hosts. Use a new directory when an input changes.

The following pairs can also be selected individually with `--variants`
and a comma-separated list of keys.

| Composition | Standard | Optimized |
|---|---|---|
| Kubernetes core | `experiment-01-core-k8s-rust` | `experiment-01-core-k8s-rust-optimized` |
| Kubernetes queue | `experiment-01-core-k8s-queue-rust` | `experiment-01-core-k8s-queue-rust-optimized` |
| P0 | `nanofaas-p0-rust` | `nanofaas-p0-rust-optimized` |
| P1 | `nanofaas-p1-rust` | `nanofaas-p1-rust-optimized` |

## Comparing existing results

Use `compare-report RUN_DIR` to regenerate the reports from saved evidence.
Join the results by composition, budget, offered rate and phase. Check
the payload and generator script hashes, repetitions, image sources, actual
emitted rates and dropped iterations before interpreting differences.

* Experiment 01 keeps the per-container CPU and memory limits. Compare
  `experiment-01-summary.csv` with the corresponding Java core or queue
  rows. Check generator qualification and sustainability alongside CPU,
  working set and latency. Rust has no JVM heap or GC metrics.
* Experiment 02 keeps the pilot's 2 CPU / 2 GiB deployment budget and
  validates the PNG digest. Compare `experiment-02-summary.csv` by P0/P1
  using correct responses per second, success fraction, correct-response
  latency and whole-deployment resource use.

The paper's high-load Table 4 used a separate P1 campaign with concurrency 4,
4 CPUs / 4 GiB and a 120-second plateau at 300 requests per second.
Its throughput is outside the scope of the two supplied protocols.
