# Optional logging in one-shot workflows

Set `oneShot.observability.logs.enabled: true` in calibration, qualification and
experiment scenarios. Legacy scenarios create no collector/backend resources
and retain their previous profile fingerprint. Example:

```yaml
oneShot:
  observability:
    logs:
      enabled: true
      endpoint: http://10.83.80.1:3100/loki/api/v1/push
      cpu: 0.10
      memoryMiB: 64
      bufferMiB: 256
      environment: local
      campaignId: my-campaign
      backendOwned: true
      backendBind: 10.83.80.1
      exportLimit: 5000
```

One-shot workflows run their own Loki on the operator host through the shared
Workbench platform: `backendOwned: true` is required, and an external endpoint
is refused when the plan is built. Set `backendBind` to the operator host's
private VM-facing IPv4 address; the endpoint must be reachable from every VM.
Loki uses NanoFaaS's `deploy/observability/loki.yaml` and stores into the run's
`logging/backend-data`. The Workbench pins the collector image by digest, so
`image` cannot be changed. The logging-overhead pilot below is not migrated
yet: it still owns Loki/Grafana through NanoFaaS's
`deploy/observability/compose.yaml` (fixed images, CPU 1.5 and RAM 768 MiB in
total, reserved outside the VMs). Collector RAM is included in the node's memory accounting.
Collector CPU is a per-container limit and may share the VM's CPU with function
replicas; enabling logging does not require lowering function CPU quotas.
Backend disk reserve includes 72-hour retention and must be monitored separately.

Use a NanoFaaS source tree containing the logging deployment assets. Every VM
uses an independently owned Fluent Bit container and persistent state volume.
Docker `json-file` is required for managed function capture; the agent itself
uses `local` to avoid recursive collection. Control-plane and function
specifications select JSON, but the SDK's separate one-shot measurement protocol
is unchanged. Collectors add node, campaign, run, mode and role metadata; request
IDs are JSON fields, never Loki labels. Unknown epoch metadata is not inferred.

Sonata keeps the collector alive through its platform/function consumers.
On teardown it allows at most five two-second drain polls (each metrics request
has a three-second timeout), then stops the collector with a 15-second grace
period. It archives the stopped collector's SQLite state and buffered chunks to
`logging/<nodeId>/collector-state.tar.gz` and verifies the transferred SHA-256
before removing its state volume. This archive can retain records not yet in Loki;
replay is an operator recovery action using the same collector configuration and
can duplicate delivered records. It is not an automatically replayed log archive.

Metrics, resource snapshots, collector logs and bounded Loki query results are
also retained with hashes. `status.json` separates `exportStatus` from `collection`
delivery counters and `stateArchive`. Missing counters, pending records, known
drops, failed query/archive or truncation produce `partial`; a successful query
alone cannot prove delivery. Counters describe records observed by the collector,
not proof that every source line was observed. Archive failures are explicit run
errors. Other owned resources still clean up; a failed sole-copy state export
retains its volume and containing VM for manual recovery rather than deleting raw. Export failure does not rewrite SDK completions or
error accounting. The per-node query cap is 5000 entries, so
large runs need external retention/query export as well. This is not a complete
archive promise.

By default NanoLab reads the queue category from the NanoFaaS checkout it runs:
the package that holds `QueueObservation.java`. NanoFaaS moved it from
`execution` to `scheduler` in 01f9e85ed (2026-12-13), so the CI pin and the
revisions from c0d15e3d (2026-10-29) resolve to
`it.unimib.datai.nanofaas.execution.QueueObservation`, later revisions to
`it.unimib.datai.nanofaas.scheduler.QueueObservation`. Revisions before
c0d15e3d (2026-10-29) have no queue observation, and a log-enabled run on them
is refused. [nanofaas-revisions.md](../../../docs/nanofaas-revisions.md) lists the revisions
the October-November experiments used. Set `queueLogger:
scheduler` or `queueLogger: execution` to choose it explicitly. The resolved
name is part of the logging fingerprint, so a calibration made with one
category is never reused for the other. NanoLab uses the name for the Java
logger setting and the per-node Loki query. A
Rust control plane identified by the verified recipe distribution (SDK and
build mode both `rust`) receives `--nanofaas.queue-observation=true`.
Rust one-shot deployments require the `offload`, `forecasting`, `p2p-discovery`,
`container-deployment-provider` and `sync-queue` modules. A Rust edge can use
the current settings with up to three edges in the topology. Larger topologies
require a transport concurrency setting that this Rust runtime does not expose.
For Rust edges, NanoLab passes the startup settings embedded in the Java
one-shot-local recipes. Forecasts expire after five minutes unless the plan
specifies another age. The peer timeout is 500 ms, the preparation budget
is five seconds and the clock tolerance is 100 ms with a five-minute sample age.

Each node export retains its raw events and derives `queue-timings.jsonl`
by correlating process ID, execution ID and attempt. Queue wait is the
difference between the monotonic admission and closing timestamps in that
process. Historical `RETURNED` records can open another interval in the same
attempt. Missing or ambiguous boundaries produce `measurementComplete: false`
and a null wait. An empty export reports unavailable timing. If queue samples
show work on that node, the export status records missing queue events.

Preflight records actual collector image IDs, staged configuration hashes and
container CPU/RAM limits. With logging enabled, the profile fingerprint also
includes the category and a version for the timestamp semantics. Record the
runtime source revisions and regenerate calibration for the new configuration
before comparing series. Calibration compatibility with logging disabled
does not depend on the queue logger selection.

Live qualification of the queue logging path with pinned Java and Rust
deployments and Loki is pending.

Before calibration, run the paired interference gate. The reproducible
`edgelab logging-overhead` pilot owns six heterogeneous Multipass VMs,
uses existing Sonata bootstrap/lifetimes, identical CPU-bound input and fixed
arrival rates for three off/on pairs. It records raw k6 samples, HTTP goodput/p95,
generator deficit and cumulative CPU/block-I/O counters bracketing each measured
window for workloads, collectors and owned Loki/Grafana. Mean cores use that
bracketing interval (including sequential sampling overhead); RAM readings are
window endpoints, not peaks. Supplementary Docker snapshots are also retained,
with all owned VM cleanup
verified. Supply the tested NanoFaaS native/function image archive and private
host endpoint. This pilot has one replica per node and P2P disabled: it does not
qualify the complete scientific campaign. Repeat the gate on the frozen campaign
stack/topology/replica counts before publishing calibration profiles. Preserve
failed gates; never select only favorable trials.

The pilot keeps both nominal rate × duration and actual generated/completed
counts. k6 can schedule a boundary iteration; success requires every actual
request to complete, no dropped iterations and no deficit against the nominal
count. Its checksum comparison ignores the changing invocation envelope and
compares the successful u64 output without JavaScript number precision loss.

Protocol v2 spreads each fixed arrival rate across the CPU quota period with
identical deterministic 0–100 ms phase offsets in all windows. The original
fixed-phase series failed the 5% p95 gate and remains archived; its tightly
clustered per-node timings shifted between windows. This protocol revision
does not change images, payloads, rates or logging budgets.


The frozen functional observation binds a Sonata supervision sink before provisioning and runs one owned health thread independently of CLI polling. `supervision.jsonl`, `status.json`, and `result.json` complement existing collector and VM/container evidence. Archive verification starts only after all writers join. Required-service liveness reuses sampler Docker inventories; missing samples remain reported evidence. See [launch command and lifecycle](one-shot-workflows.md#autonomous-supervision-of-the-frozen-functional-observation).


For the frozen observation, control-plane, Fluent Bit and owned Loki liveness
watchers cover each resource's acquired lifetime, including warm instances and
precheck. Service checks use the configured collection timeout; sampler liveness
uses Docker inventory independently of cgroup counter availability.

Collector release stops its writer and verifies the transferred buffering state.
After all collectors release, owned Loki is stopped and its store,
`logging/backend-data`, stays in the run with a SHA-256 inventory
(`backend-data-sha256.json`). A limited or failed query
is labelled partial; the stopped raw store preserves delivered chunks beyond the
query limit, including streams sharing timestamps. Failed raw export or evidence
writes produce a nonzero operational result. If collector state
cannot be exported, its volume remains and its owned VM is stopped and retained;
`logging/<node>/recovery.json` and the final cleanup notes identify the storage.
All other owned resources clean up normally. Recovery is manual, without retry
or replay. A disk failure can prevent writing a receipt; it does not authorize
deletion of the sole raw copy. Final archive copying runs after all
writers join, with no concurrent archive mutation.

Final collection uses Workbench's `collect_mode: final`: stop the owned collector,
archive its storage, verify SHA-256 at both ends, and preserve the source.
`workbench/<host>/<instance>/collection.json` records the outcome; Nanolab decides
whether that evidence permits infrastructure release. Metrics or diagnostic
failures remain visible even when raw recovery succeeds.

A pending `logging/<node>/recovery.json` blocks fleet destruction after a process
restart too. Remove that marker only after explicitly recovering and verifying
the retained state; a previous successful receipt does not clear it automatically.
