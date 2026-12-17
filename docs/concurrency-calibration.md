# Concurrency and lifecycle calibration

`nanolab calibrate run CONFIG --run-dir DIR` runs a local Docker pilot.
Optionally pass `--nanofaas-root ROOT` to record a local checkout's Git HEAD
as context in `provenance.json`. Without it, `nanofaas_commit` is null.
The control plane always comes from `control_plane_image`.
`nanolab calibrate analyze DIR` recomputes its fitted profiles and
held-out errors without provisioning. It does not publish one-shot profiles.
Use a new output directory for every campaign; existing evidence is never replaced.

The control-plane image must contain `sync-queue`, `autoscaler`,
`container-deployment-provider` and `build-metadata`. The image must be trusted:
this dedicated control plane receives the Docker socket to manage its functions.
Its API is bound to localhost. Its random container namespace and exact function
label scope cleanup; unrelated containers and global Docker settings are untouched.

```yaml
control_plane_image: nanolab-calibration-control-plane:b76e69e3
function_cpus: [0, 1]
platform_cpus: [2, 3]
io_cpus: [4]
concurrency: [1, 4]
quotas: [0.5, 1.0]
workloads: [cpu, io, mixed]
train_loads: [0.15, 0.5, 0.85]
test_loads: [0.35, 0.65]
train_repetitions: 2
test_repetitions: 1
duration_s: 10
lifecycle_repetitions: 1
idle_timeout_s: 150
```

NanoLab packages the probe's `go.mod` and `go.sum` and retains both under
`DIR/build`. The `probe_sdk` field in `provenance.json` records the SDK module,
version and checksum in place of `nanofaas_sdk_diff`. A cold Docker build needs
access to the published Go modules. Tests and compilation run offline.
Docker builds and tests a bounded synthetic probe with
CPU work, touched per-request memory and real HTTP I/O to a separately budgeted
delay server. All three workloads use the same SDK. These are controlled probes,
not a substitute for profiling application images and their input distributions.
The default builder is `golang:1.27`; the resolved images are recorded.

Every function uses **DEPLOYMENT**. Warm measurements fix one replica with
`strategy: NONE`; the control plane applies CPU and memory limits and guest CPU
affinity. The collector verifies `cpu.max`, `memory.max`, `memory.swap.max` and
`cpuset.cpus.effective` inside the resulting container. Swap is disabled for the
function. The I/O/telemetry companion and control plane use disjoint guest CPU
sets. The open-loop Poisson generator runs on the client host and records its
scheduling lag, failures, execution IDs and handler-reported service duration.
The companion forwards telemetry only to this campaign's container namespace.

Sync queue admission prediction is explicitly disabled to avoid confounding
service/queue calibration with its warmup and wait-estimator policy. Queue wait
expiry and the platform's execution ownership bounds remain. Any unsuccessful
request invalidates a lossless profile point, while retaining its raw evidence.
To study admission policy itself, a separate protocol is required.

Warmup is separate from collection. The grid is anchored by measured CPU demand
and low-load handler duration, not an assumed linear CPU speedup. Each phase runs
for at least `duration_s` and enough time for 40 expected arrivals. It is a short
pilot: fewer than 200 completions raises a tail-sample warning. Rates above 500/s
or more than 50,000 expected requests per phase are rejected. Increase the bounded
protocol deliberately for larger experiments, including a dedicated load generator.

Training repetitions and validation repetitions use freshly managed containers.
Only training rows fit the profiles and resource coefficients. Validation uses
intermediate load levels, and interpolation is rejected outside observed training
rates. Reported MAE, RMSE and bias keep native units; SLO error is a fraction.
Memory fits `M0 + M1 * observed_peak_active`, including warm-idle observations.
This is an empirical occupancy fit: it does **not** prove memory scales linearly
with thread count and must not be used as a safe OOM-avoidance reservation.

The lifecycle phase registers `INTERNAL`, minimum zero and maximum one replica.
It checks that the container is absent, invokes to wake it, records the new
container identity and cold response, invokes warm, then stops sending work.
It waits for the autoscaler to delete the container; there is no benchmark-issued
stop. The last-present/first-absent observations bracket idle dismissal relative
to the last successful client response. A missing dismissal is right-censored,
never replaced by the configured timeout. The current NanoFaaS source has a
60-second zero-recommendation stabilization window plus controller polling,
cooldown and wakeup conditions. The observed interval, not this constant, is the
measurement. Images are cached: these cold activations exclude image download.
Cold end-to-end latency includes deployment, readiness, dispatch, network and
handler time. Subtracting handler duration does not isolate pure process startup.

`hardware.json` contains repeated fixed-work CPU benchmarks before and after the
campaign. Per-vCPU coefficient of variation or median drift above 15% (configurable
in advance) fails the hardware gate. On Apple silicon guest affinity does not
select physical P/E cores; CPU IDs must never be interpreted as core types.
Docker Desktop results are conditional on the host, VM and background workload.
A Linux node with verified physical affinity is needed for hardware-comparable
parameters. Do not transfer VM core-second coefficients blindly to edge nodes.

Evidence includes config, source/image identity, cgroup samples, Prometheus
counter deltas, raw requests, per-run summaries, lifecycle traces, fitted profiles,
individual validation residuals and a Markdown report. Queue means require timer
counts to match the completed cohort. Percentiles are never added or subtracted.
The delay cost input is mean queue wait plus positive mean handler slowdown;
policy weights and SLO limits are choices, not coefficients inferred from timings.

This pilot does not certify steady state, maximum sustainable capacity,
co-tenancy interference, confidence intervals or p95 precision. The stationary
warm profile and nonstationary lifecycle observations are separate artifacts;
using cold-start probabilities and idle holding costs in the optimizer requires
a temporal extension of the warm model.

Coverage is explicit: missing or invalid planned repetitions yield
`exploratory-partial`; a complete diagnostic campaign yields
`exploratory-complete`. Neither label certifies acceptable prediction accuracy.
A CPU stability failure or absence of scorable validation yields `not-qualified`.
Guest `/proc/stat` deltas also exclude phases when a control-plane or I/O core
averages at least 80% busy. This checks guest CPU pressure, not host-side physical
affinity or every possible bottleneck. Lifecycle summaries retain dismissal bounds,
right censoring, observed idle memory-time/CPU consumption, and configured CPU
budget-time separately.
