# Benchmark campaigns

NanoLab owns the measurements in [Java issue 240](https://github.com/Nanofaas/nanofaas-control-plane-java/issues/240).
Keep the Java and Rust control planes responsible for their API and metrics.
Use the platform BOM to choose the implementations, SDK and function catalog.
See [local Rust measurements](../scripts/rust/README.md) for footprint, queue,
timer, concurrency, catalog and keyed retry workloads.

## Run one virtual-user profile

Install NanoLab from this checkout. Use a clean platform checkout with its
Gradle wrapper, Java 25, k6, Docker Compose and a clean functions checkout at
the BOM revision. The following example renders a plan before running it.

```bash
export NANOFAAS_ROOT=/path/to/nanofaas
export NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions
work=$(mktemp -d)
recipe="$PWD/packages/nanolab/src/nanolab/assets/presets/recipes/loadtest-container-jvm.yaml"
cat > "$work/quick.yaml" <<YAML
workflow: loadtest
backend: container
recipeProfile: "$recipe"
functions: [word-stats-java]
loadProfile: quick
YAML
nanolab plan "$work/quick.yaml" --environment local.yaml
nanolab run "$work/quick.yaml" --environment local.yaml --run-dir "$work/run"
```

The run builds JVM artifacts and uses the local registry, control plane,
Prometheus and k6. Reserve the local ports and use a fresh run directory.
For this profile the traffic lasts 40 seconds, excluding builds and cleanup.

| `loadProfile` | k6 stages as seconds and target VUs |
| --- | --- |
| `quick` | 5s:3, 15s:8, 15s:12, 5s:0 |
| `standard` | 10s:5, 30s:10, 30s:20, 30s:20, 10s:0 |
| `stress` | 20s:10, 60s:20, 60s:35, 60s:35, 20s:0 |
| `custom` with `loadSeconds: 120` | 12s:5, 36s:10, 48s:20, 18s:20, 6s:0 |

Users pause for the same time and arrive together, more of them than a function
runs at once. So the control plane is built with `async-queue` on every backend,
unless the scenario chooses its own modules or a prebuilt image: without a queue
most of `quick` would be refused with 429.

Set `loadVus` to rescale a profile's peak. Positive stages keep at least
one VU and the final stage drains to zero. Custom runs require at least
30 seconds. Phase minima of 5, 10, 10, 5 and 5 seconds can extend short
requests. For example, 30 seconds expands to 37. Use these profiles on a
single-function load test without autoscaling or concurrency control.
`payloadProfile` independently selects the input size in the functions
catalog where supported by the workload.

## Compare builds

Follow the [comparison instructions](../packages/nanolab/README.md#recipe-runtime-comparison)
for `nanolab compare`. The comparison matrix holds the functions and load
constant across variants. It records source revisions, immutable profiles
and a receipt selecting the measured attempt of each repetition.

The HTML page shows the mean and half-range across completed runs. The
adjacent `comparison-report.json` (schema version 1) uses the first variant
in the manifest as its baseline. For each candidate, only repetitions
measured on **both** builds enter the statistics. Check the repetition list
before interpreting deltas. An empty list means no comparable observations.
The file records the SHA-256 of the exact manifest bytes. Each metric has
the mean, median, minimum and maximum for both builds and their differences
(candidate minus baseline). Latencies are milliseconds, throughput is requests
per second and the HTTP failure rate is a fraction. Heap peak in bytes and
GC pause time in seconds appear only with measurements for every paired run.
GC counter resets are handled separately per publisher.

Both k6 summary formats are supported. A declared `rate` or `value` takes
precedence. For count-only `http_req_failed`, `passes` counts failures and
`fails` counts successes. The request count must be positive and the
available sample counts must be consistent. Invalid measurements cannot
establish a zero error rate.

## Ownership and migration

The reference inputs come from Java commit `3327c4aa723d743a07d6b5bcd4110d4c917bef84`.
Commit `ae530a62c` removed the old experiment launchers.

| Former responsibility | Current owner |
| --- | --- |
| Staging matrix, campaign execution, retries | NanoLab `comparison/matrix.py`, `cli/comparison.py` and `comparison/cells.py` |
| Aggregation, baseline deltas and report | NanoLab `tasks/loadtest/comparison_report.py`. Release thresholds and comparable historical profiles remain in `release/metrics.py` |
| k6 summary normalization and workload stages | NanoLab `metrics/interpretation.py` and `plans/loadtest.py` |
| Local offload benchmark topology | NanoLab `assets/compose/offload-loadtest.yaml`. The plan supplies the Java build context |
| k6 scripts, payload selection | NanoLab `assets/k6/` and the selected scenario |
| Deterministic corpus generation and family data | [Functions catalog](https://github.com/Nanofaas/nanofaas-functions/tree/main/functions/test-data) |

The old wizard, random payload generator, promotion commands and staging
directory format are retired. Keep historical manifests, checksums and raw
outputs in their original repository. The current report reads measured
attempts only. It never rewrites archived campaigns.
