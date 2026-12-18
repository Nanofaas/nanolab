# Azure Rust concurrency calibration

`nanolab calibrate azure` runs the five existing NanoFaaS Rust workloads on a
dedicated Azure Spot stack/loadgen pair. It is a Sonata workflow and uses the
existing NanoLab Azure provider, `azure-vm-sdk`, and its OpenTofu workspaces for
creation and teardown. It does not create VMs through a separate Azure CLI path.
Azure CLI calls verify ownership/facts and restrict the owned network rules.

```bash
nanolab calibrate azure protocol.yaml \
  --environment azure.yaml \
  --run-dir runs/rust-calibration-001 \
  --nanofaas-root /path/to/nanofaas \
  --functions-root /path/to/nanofaas-functions

# Repeat only the fit, without Azure or new measurements:
nanolab calibrate analyze runs/rust-calibration-001/results
```

Use a trusted functions checkout with Cargo available locally. Initialize the
pinned SDK with `git submodule update --init .nanofaas/sdk` in that checkout.
Before contacting Azure, NanoLab runs the committed `scripts/prepare.py` in a
temporary export to vendor locked Rust dependencies. This may need network
access on the operator machine. All five handlers share one Rust image.
NanoLab records both revisions and the workload archive SHA-256 in
`provenance.json`. Only the stack receives this archive and checks its digest
before extracting it separately from the control plane.

Omit `--functions-root` only for historical server checkouts containing
`functions/rust/one-shot-workload`. Calibration ignores `NANOFAAS_FUNCTIONS_ROOT`.

Copy the packaged `assets/calibration/azure-rust.yaml` as `protocol.yaml`.
An environment must declare exactly two distinct, newly managed roles, `stack`
and `loadgen`, Azure priority `Spot`, an existing SSH public key and a pinned
Ubuntu image URN. The stack needs at least four guest-visible physical core
groups. The reference configuration uses `Standard_D8s_v5` for the stack and
`Standard_D2s_v5` for the loadgen; do not use burstable B-series machines for
measurements. Use a fresh run directory and VM names not already in Azure.

```yaml
provider: azure
roles:
  stack: {name: my-calibration-stack, disk: 64G, user: azureuser}
  loadgen: {name: my-calibration-loadgen, disk: 30G, user: azureuser}
azure:
  resource_group: your-existing-resource-group
  location: westeurope
  priority: Spot
  eviction_policy: Deallocate
  max_bid_price: -1
  vm_size: Standard_D8s_v5
  loadgen_vm_size: Standard_D2s_v5
  image_urn: Canonical:ubuntu-24_04-lts:server:24.04.202607140
  operator_source_cidr: auto
  ssh_key_path: /path/to/key.pub
```

The price setting and available Spot capacity must suit the operator's account.
Eviction uses Deallocate so an interrupted VM does not immediately lose its
disk. Successful runs delete both VMs and their provider-owned resources.

## What is measured

The workload names are `one-shot-arithmetic`, `one-shot-sort`, `one-shot-memory`,
`one-shot-matrix` and `one-shot-mixed`. Inputs come from the same packaged
multifunction one-shot preset and are saved in `results/config.json`. Mixed is a
sequential combination of arithmetic, sorting, memory and matrix work; none of
these workloads exercises an external I/O dependency.

The Rust image and JVM control plane are built natively on the stack VM using
the NanoFaaS Dockerfiles, from `git archive HEAD`. Dirty working-tree changes are
excluded. The selected modules are sync-queue, autoscaler,
container-deployment-provider and build-metadata. Images and source archives
are recorded. Dockerfile base tags are resolved at build time: compare recorded
image identities before treating a later rebuild as the same binary.

The control plane manages one function container at a time. Warm runs use fixed
one-container capacity; concurrency and CPU quota vary independently. The
one-shot single-handler profile is not enabled. The Rust SDK still supplies a
matching terminal physical-release receipt for every successful request.
`service_*` denotes **physical slot occupancy**, including SDK release overhead,
not pure handler time. Response time is measured on the dedicated loadgen's
monotonic clock; no subtraction of timestamps across VMs is used.

Guest-visible SMT siblings stay together. Two core groups serve functions, one
serves the control plane, and the remaining groups serve monitoring. Every
function's cgroup CPU quota, memory/swap limits and affinity are checked.
Per-vCPU native CPU-kernel measurements before and after the campaign detect
dispersion/drift. This cannot establish hypervisor-level physical affinity.

Arrivals are Poisson and open loop. The raw generator ledger retains scheduling
lag and terminal HTTP outcomes. Physical occupancy is polled at a target 50 ms
period, also during the idle baseline used to subtract diagnostic CPU overhead.
The observed peak active count is sampled and may miss brief peaks. Cgroup
memory is sampled resident usage, not a guarantee of the mathematical worst case.

Training and validation use separate fresh-container repetitions. The offline
fit estimates nonnegative baseline/per-active memory coefficients and CPU demand;
configuration-specific load profiles predict latency/congestion only inside the
training envelope. The default two-second sync-queue wait timeout can reject
requests at high load; those phases remain in the raw ledger and are excluded
from lossless-profile fitting. The preliminary rate anchor is measured
sequentially and is not a guarantee of sustainable concurrent throughput. Outputs contain MAE, RMSE, signed bias and maximum absolute
error on held-out runs. Failed requests, missing proofs, excess generator lag or
infrastructure CPU pressure invalidate a phase. Quantiles from fewer than 200
requests carry a tail-sample warning. Profiles remain diagnostic, not published
optimizer inputs or a statistical certification.

Lifecycle probes use real `INTERNAL`, min=0/max=1 autoscaling. They verify an
absent function container, send cold and warm requests from the loadgen, and
observe actual removal without issuing a benchmark stop. Cold images are cached;
image pulling is excluded. Dismissal time is interval-censored by the two-second
poll and is referenced to the stack receiving the loadgen's completion
acknowledgement. Missing dismissal remains censored, not a successful zero value.

## Artifacts and interruptions

The run directory contains source archives/hashes, dependency versions,
environment and protocol, Azure VM facts, build logs, runtime image inspection,
hardware topology, per-request receipts, metrics, cgroup samples, lifecycle
observations, `fit.json` and `report.md`. Both the stack results and the separate
loadgen ledger are downloaded before deletion.

If retrieval fails, only the affected VM is retained and deallocation is
requested. `retrieval-failure.json` names it, and `cleanup.json` reports remaining
owned VMs. Recover `/opt/nanolab/results` on the stack or
`/opt/nanolab/loadgen-results` on the loadgen before deleting it through the same
provider/OpenTofu workspace. Retained disks continue to exist. Do not delete the
SDK's local state until its resources have been removed. A failed/evicted run
cannot be resumed into the same evidence directory or presented as complete.
