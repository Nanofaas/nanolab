# Reproduce the local evidence

All commands run from the NanoLab branch unless an outside directory is stated.
Use Python and dependencies from the unchanged `uv.lock`. Product revisions and
root semantics are fixed in `protocol.md`. No command here authorizes cloud
resources, remote publication or product edits.

## Local source pilots

Create a fresh workspace for every run. The temporary source inputs are pinned
clean checkouts, not the operator's product checkouts. NanoLab stages official
builds in the run workspace. The registry used by container recipes is local.

```bash
export NANOFAAS_ROOT=/tmp/nanolab-evolution-platform
export NANOFAAS_FUNCTIONS_ROOT=/tmp/nanolab-evolution-functions
export NANOFAAS_SDKS_ROOT=/tmp/nanolab-evolution-sdks
export GRADLE_USER_HOME=/tmp/nanolab-evolution-gradle
export ORG_GRADLE_PROJECT_nanofaasProtocolSdkDir="$NANOFAAS_SDKS_ROOT"
export ORG_GRADLE_PROJECT_nanofaasProtocolSdkRevision=2dfcf116793a517b6fd3da2fcc9ecfc1dd6412cd
export CARGO_HOME=/tmp/nanolab-evolution-cargo
export PATH="/home/michele/.cargo/bin:$PATH"
# Choose a new path; do not overwrite earlier evidence.
export NANOLAB_WORKSPACE=/tmp/nanolab-evolution-new-run
.venv/bin/nanolab run deployment-lifecycle-container.yaml --environment local.yaml
```

Run the pilots sequentially with these Java/Rust input pairs:

| Pilot | Java | Rust |
| --- | --- | --- |
| Container lifecycle | `deployment-lifecycle-container.yaml` | `docs/testing/evolution-20261223/inputs/deployment-lifecycle-container-rust.yaml` |
| Container autoscaling | `autoscaling-cycle-container.yaml` | `docs/testing/evolution-20261223/inputs/autoscaling-cycle-container-rust.yaml` |
| Kubernetes lifecycle | `deployment-lifecycle-k8s.yaml` | `docs/testing/evolution-20261223/inputs/deployment-lifecycle-k8s-rust.yaml` |

Kubernetes requires a running Docker-driver Minikube selected through an
isolated `MINIKUBE_HOME` and `KUBECONFIG`. Do not change the operator's context.
Use a new workspace for every row and keep it through evidence collection.
For baseline runs, export the initial Git revision with `git archive` and set:

```bash
export PYTHONPATH=/tmp/nanolab-evolution-baseline-code/packages/nanolab/src:/tmp/nanolab-evolution-baseline-code/packages/tui-toolkit/src
```

Unset `PYTHONPATH` for candidate runs. A replay of archived initial code after
editing is retrospective evidence, not a contemporaneous baseline measurement.

To capture secret-free loopback fixture HTTP requests/responses, link
`scripts/evolution-record-curl.py` as `curl` in a temporary PATH directory and
set `NANOLAB_HTTP_EVIDENCE` to a new evidence directory. It delegates to
`/usr/bin/curl`, retains exit status and streams, and traces only loopback URLs.
It does not capture HTTP generated inside containers or by k6; retain their
native artifacts separately. Instrument both sides of any new differential
comparison consistently. Do not equate missing traces with equal responses.

## Independent checks

```bash
env -u NANOFAAS_ROOT UV_CACHE_DIR=/tmp/nanolab-uv-cache \
  PATH="$PWD/.venv/bin:$PATH" bash scripts/test-pure.sh

env NANOFAAS_ROOT=/tmp/nanolab-evolution-java \
  NANOFAAS_JAVA_ROOT=/tmp/nanolab-evolution-java \
  NANOFAAS_PLATFORM_ROOT=/tmp/nanolab-evolution-platform \
  NANOFAAS_FUNCTIONS_ROOT=/tmp/nanolab-evolution-functions \
  NANOFAAS_SDKS_ROOT=/tmp/nanolab-evolution-functions/.nanofaas/sdk \
  .venv/bin/pytest -c packages/nanolab/pyproject.toml packages/nanolab/tests \
  -m nanofaas --cov-config=packages/nanolab/pyproject.toml --cov-append

env PATH="$PWD/.venv/bin:$PATH" .venv/bin/python -c \
  'from nanolab.devtools.quality import main; main()'

PYTHONPATH=/tmp/nanolab-metrics .venv/bin/python scripts/evolution-metrics.py . \
  --extra-area packages/nanolab/src/nanolab/tasks/loadtest/sampling.py
```

The metrics environment contains Radon 6.0.1. The scanner digest must match the recorded formatted-tool digest; the
format-equivalence receipt links it to the unchanged baseline tool. Verify
identical baseline measurements as described in `protocol.md`. Include extracted files in identified-area totals.
Run `scripts/evolution-plan-timings.py --baseline /tmp/nanolab-evolution-baseline-code
--cli "$PWD/.venv/bin/nanolab"` with the explicit platform/functions/SDK roots,
when no build or load test is active. It records all seven samples for each
of the three pilot plans and applies the fixed tolerance. These are offline
plan timings only, not service performance or E2E throughput parity.

## Lossless evidence storage

Raw artifacts whose whitespace matters, and artifacts above the repository's
1 MiB pre-commit limit, are stored as gzip (the accidental unconfigured type
log uses xz). `lossless-artifact-storage.json`, `raw-evidence-storage.json` and
`traceability-lossless-storage.json` record original byte hashes. Logical
filenames in existing manifests refer to decompressed bytes. Use `gzip -dc`
(or `xz -dc`) to restore them; no baseline content, threshold or denominator
was rewritten. The inventory/traceability and HTTP comparison readers support
these stored forms. `baseline-metric-tool.txt.gz` retains the exact original
scanner bytes and matches the tool hash inside `baseline-metrics.json`.

## Final installed candidate and serial verification

The final freeze uses `final-v3-*` artifacts. Files named `final-*` without `v3`
are earlier checkpoints. The first v3 full-suite attempt ran alongside official
builds and failed a two-second soak timing assertion; the same fault family also
failed on archived baseline in a follow-up. Neither test nor threshold changed.
The final full package rerun is named `final-v3-idle-*` and runs after all runtime
work. Its source contracts append coverage only if the pure command succeeds.

Recreate the installed package with the unchanged lock (use fresh output paths):

```bash
uv export --locked --all-packages --no-dev --no-editable --no-hashes \
  --no-emit-workspace --output-file /tmp/nanolab-evolution-constraints.txt
uv build --all-packages --offline --out-dir /tmp/nanolab-evolution-final-wheels-v3
uv venv --python .venv/bin/python /tmp/nanolab-evolution-installed-v3
uv pip install --offline --python /tmp/nanolab-evolution-installed-v3/bin/python \
  --constraint /tmp/nanolab-evolution-constraints.txt \
  /tmp/nanolab-evolution-final-wheels-v3/nanolab-0.6.0-py3-none-any.whl \
  /tmp/nanolab-evolution-final-wheels-v3/tui_toolkit-0.6.0-py3-none-any.whl
(cd /tmp && /tmp/nanolab-evolution-installed-v3/bin/python \
  /home/michele/Documents/nanolab/scripts/smoke-installed-wheel.py)
```

Offline packaging requires the recorded dependencies/build backend in the local
cache; do not remove build isolation to work around an absent backend. The
attempt without isolation failed and is retained as a harness error. All 368
installed production files are compared to `final-v3-source-sha256.json` in
`final-v3-installed-source-verification.json`.

Use the source-pilot commands above with this installed `nanolab`, from `/tmp`,
and a fresh owned workspace per row. `final-v3-pilot-executions.json` records
exact argv, paths and exit statuses. Source-independent distribution replay is
specified in [the standalone recipe](checkpoint-v1-standalone-replay.md); select
the v3 executable and new workspace names. The v3 CLI receipt distinguishes
Java CLI against Java/Rust from the separate native Rust CLI variant. No server
label, client language or zero exit code alone is an identity/parity proof.

To retain a completed source run without copying its checkout or kubeconfig:

```bash
.venv/bin/python scripts/evolution-collect-evidence.py \
  /tmp/nanolab-evolution-final-v3-pilot-1-java \
  /tmp/nanolab-evolution-new-evidence-copy
```

The collector refuses an existing destination and allowlisted symlinks. Its
manifest hashes refer to original bytes before gzip. Keep the initial evidence,
including failures, when repeating a row.
