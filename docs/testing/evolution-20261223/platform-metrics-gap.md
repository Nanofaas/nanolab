# Autoscaling Rust metrics gap — requires a platform decision

The second candidate pilot is **FAIL**. k6, server/function image identity,
autoscaling verification and cleanup pass, but the metric completeness gate
rejects 19 required queries. The Java baseline and candidate pass the same
workload. NanoLab thresholds and metric requirements have not been relaxed.

## Revisions and identity

Platform `4289bdbc71ba1de249883905021b5d097801fcda`; Java
`2c387a4ba35fe839010838392d3b55911f35ba64`; Rust
`8a5149a5792c4c0ff04d85323ed312f8402ed0c7`. The matched modules are
`container-deployment-provider`, `autoscaler`, `async-queue`, `build-metadata`.
Both use the same JVM word-stats function and autoscaling configuration.

The observed Rust image is
`sha256:cdd19ee5d05b0573c385898c1e0ca51144f8fd8b8c9d0c00a7d0f7d85819f197`.
The direct Java comparison uses the verified baseline image
`sha256:5c79e22b14d9ec3cf3813488e4ecbdbdc4c02c37d43d6b59ea8e98e105b5c2ab`.
Build metadata reports the expected clean source revisions. Both direct
containers were inspected against their requested image IDs and removed.

## Observed behavior

- Through NanoLab: `pilot2-candidate-rust.log` records a successful 130.2-second
  k6 task and 90-second replica verification, then a metric completeness failure.
  Every release succeeds. `evidence/autoscaling-rust-candidate-failed/` retains
  raw Prometheus range results, summary, k6 output, HTTP traces, build metadata,
  live image checks and journal.
- Directly, outside NanoLab: the same immutable images were started with the
  official Compose runtime-adapter setting and advanced metrics. HTTP 200
  `/actuator/prometheus` responses contain 20 declared Rust metric families and
  86 Java metric families before workload. Raw bodies, HTTP status/headers,
  launch commands, image identities, metadata and cleanup are under
  `evidence/direct-{java,rust}-metrics-configured/`.
- Rust does not declare `process_uptime_seconds`, `process_cpu_usage`, or the
  Java `replica_snapshot_*` families. The loaded NanoLab range queries confirm
  absent series during a real workload, not merely absent idle function labels.
  `evidence/direct-metrics-comparison.json` lists the exact families and pins.
- The 19 failed queries also include JVM/Netty-specific measurements. Those are
  a separate NanoLab applicability issue: Rust should not be required to expose
  JVM heap/thread or Netty instrumentation. This does **not** justify treating
  missing generic process/replica observations as zero or silently optional.

The initial direct probes omitted the official runtime adapter and requested
an incorrect metadata endpoint; their failed logs are retained separately.
They are harness setup failures, not platform defects. The configured probes
above use the public `/modules/build-metadata` API and the correct adapter.

## Expected behavior and impact

For the requested measured Java/Rust equivalence, generic process/replica
observations need an explicit compatible public contract. No equivalent Rust
families were found in the direct advanced-metrics output. NanoLab cannot
create those server observations or infer that missing data means zero.

This prevents declaring the autoscaling pair conforming. The executed workflow
row remains FAIL; parity needing an unavailable observable capability remains
BLOCKED. Neither is removed from the required denominator. The third pilot and
remaining matrix are not certified by the successful load/cleanup substeps.

## Minimal proposed intervention (not implemented)

Confirm the intended cross-runtime metric contract in a separate platform task.
If the generic Java process/replica meters belong to it, expose their equivalent
Rust semantics, units and labels. Do not fabricate JVM or Netty meters. NanoLab
can then select runtime-specific observation groups explicitly while retaining
all common required metrics and the existing scientific thresholds.

Regression evidence should exercise each server's public advanced metrics
before and during the same registered-function load, checking finite values,
labels, units and cleanup, then rerun the ordinary NanoLab autoscaling pilot.
No test needs to inspect the product's internal source. No NanoFaaS source,
pins, Compose, Helm, SDKs or CI have been changed in this task.

## Reproduction

The NanoLab command, environment and Rust recipe are in `reproduce.md` and
`inputs/autoscaling-cycle-container-rust{,-recipe}.yaml`. The Java counterpart
is the original `autoscaling-cycle-container.yaml`.

For a direct probe, run this in a subshell on the authorized local Docker host,
using either immutable image above (already built by the official recipes):

```bash
set -eu
image=sha256:cdd19ee5d05b0573c385898c1e0ca51144f8fd8b8c9d0c00a7d0f7d85819f197
id=$(docker run --detach --user 0:0 \
  --env NANOFAAS_CONTAINERLOCAL_RUNTIMEADAPTER=docker-java \
  --env NANOFAAS_METRICS_PROFILE=advanced \
  --volume /var/run/docker.sock:/var/run/docker.sock \
  --publish 127.0.0.1::8081 "$image")
trap 'docker rm --force "$id" >/dev/null' EXIT
address=$(docker port "$id" 8081/tcp)
docker inspect --format '{{.Image}}' "$id"
/usr/bin/curl --fail --retry 30 --retry-delay 1 --retry-connrefused \
  "http://$address/actuator/health/readiness"
/usr/bin/curl --fail --dump-header metrics.headers \
  "http://$address/actuator/prometheus" > metrics.txt
```

This owns one temporary container and creates no function resources. The
NanoLab workload evidence separately covers populated function metrics.

Tracked in https://github.com/Nanofaas/nanolab/issues/156. The user authorized
continuing independent NanoLab work while NanoFaaS remains read-only.
