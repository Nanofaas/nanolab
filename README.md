# nanolab

`Nanofaas/nanolab` is the standalone home for the operational tooling extracted
from nanofaas. It contains two local Python workspace members:

- `packages/nanolab`: the nanofaas operations CLI and supporting tooling
- `packages/tui-toolkit`: shared terminal UI components

Sonata (`sonata-engine` and `sonata-tasks`) is a pinned, published dependency.

The one-shot offloading experiments are in [EdgeLab](https://github.com/Nanofaas/nanofaas-edgelab), which uses NanoLab
through `nanolab.api`.

The initial source snapshot comes from nanofaas commit
`4e0aa0751b5f3a5008012994bd4a8843de801316`. Its Git history was intentionally
not preserved.

## Development

Use the platform checkout for v3 recipes. Select a clean functions catalog at
the commit in its `bom.yaml`. For the watchdog probe, also set
`NANOFAAS_SDKS_ROOT` to a clean SDK checkout at `sources.sdks.rev`.

```bash
export NANOFAAS_ROOT=/path/to/nanofaas
export NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions
```

For example:

```bash
NANOFAAS_ROOT=/path/to/nanofaas uv run --package nanolab nanolab plan deployment-lifecycle-container.yaml
NANOFAAS_ROOT=/path/to/nanofaas uv run --package nanolab nanolab run deployment-lifecycle-container.yaml
```

Or use the bundled launcher, which checks for `uv` and forwards all
arguments — equivalent to `uv run --package nanolab nanolab ...`:

```bash
export NANOFAAS_ROOT=/path/to/nanofaas
export NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions
./nanolab.sh plan deployment-lifecycle-container.yaml
```

## Presets and operator workspace

For installed Python use, see the shared [planning and execution operations](docs/python-api.md).

Distributed scenarios, recipes, payloads and environment templates have one
canonical home: `packages/nanolab/src/nanolab/assets/presets/`. Source and wheel
installations use the same tree. Diagnostic helpers and probes live in
`assets/diagnostics`; k6 workloads remain in `assets/k6`.

CLI commands accept a preset name, such as `deployment-lifecycle-container.yaml`
or `--environment multipass.yaml`, or an explicit file path. An existing explicit
file wins; a basename next searches the operator's `scenarios/` or `environments/`
directory, then the distributed presets. A missing nested path is an error.
Relative recipe and soak-policy references resolve beside the selected scenario.

`NANOLAB_WORKSPACE` selects the operator workspace; it defaults to the current
directory. It owns `profiles/`, `runs/` and custom input directories. `--run-dir`
overrides the result destination. Copy templates into that workspace before
editing them; environment `.yaml.example` files contain placeholders and require
operator configuration. The TUI combines distributed environment presets with
operator environment files, with operator files taking precedence.

### Resume an interrupted scenario

Start with an explicit directory, for example
`nanolab run cli-contract-container.yaml --run-dir runs/check`. Repeat the
same command with `--resume` after an interruption. Only use a trusted
directory from the same scenario, source and environment.

Each scenario run records Sonata task outcomes in `workflow.jsonl`.
Validation, load tests, CLI and offload scenarios resume in place.
A source-keyed Kubernetes control-plane image build can
be skipped only if Docker still reports the recorded image ID on its build
role. Push, deployment and registration are checked or run again. Measurements
always run again. If a non-idempotent step was interrupted, reconcile its
side effects and start a fresh run. A different workflow fingerprint also
requires a new directory. Do not combine resume with partial selection or
`--keep` or `--teardown`.

Paired measurements (module cost and idle reactivation), contract,
heap, soak and multiarch scenarios require a complete lifetime. Their journals
are for diagnosis only. `--resume` is rejected even after a recorded task
failure. Reconcile any remaining resources and explicitly start a new run
in a fresh directory. The comparison
commands retain their own lifecycle rules.

The previous checkout directories (`scenarios-v2`, `recipes`, `environments`)
are replaced by preset names or explicit operator paths. For example,
`nanolab plan scenarios-v2/deployment-lifecycle-container.yaml` becomes
`nanolab plan deployment-lifecycle-container.yaml`. Custom configurations and
their sibling recipe/payload files remain ordinary operator-owned inputs.

## Tests and supported NanoFaaS source

Use the platform BOM to select compatible control-plane, SDK and function
revisions. Keep the platform, Java and functions checkouts separate and run
`git submodule update --init .nanofaas/sdk` in the functions checkout.
The platform owns Compose, Helm, recipes and the pin for each implementation.

Docker validation selects running replicas by NanoFaaS function/replica labels
and checks their full container IDs, so legacy and hashed container names work.
Unsupported runtime directories do not
prevent discovery of supported functions. Explicitly selecting an unsupported
runtime fails before provisioning. Rust functions use their packaged Dockerfiles
and support the same build, deployment and artifact-contract workflows as Go.
See the [Rust qualification and source compatibility evidence](docs/archive/plans/2026-10-09-rust-functions-evidence.md).

Pure tests run without a NanoFaaS checkout:

```bash
env -u NANOFAAS_ROOT uv run --locked --all-packages --all-groups pytest -c packages/nanolab/pyproject.toml packages/nanolab/tests -m 'not nanofaas' --no-cov
```

Checkout contracts carry the `nanofaas` marker (or request the `nanofaas_root` /
`nanofaas_checkout` fixtures). With `NANOFAAS_ROOT` set, the suite reads an isolated
`git archive` of HEAD; the operator checkout stays read-only. Run the complete
suite for combined coverage, or select contracts with `-m nanofaas`.
A configured but invalid checkout is an error, rather than an implicit skip.

Repository quality commands are development tooling:
`uv run --all-packages --all-groups python -m nanolab.devtools.quality` and
`uv run --all-packages --all-groups python -m nanolab.devtools.package_report`.
The public console command is `nanolab`.

### Local validation with standalone functions

For a local `validate` scenario with `backend: container` and no
`recipeProfile`, set `NANOFAAS_FUNCTIONS_ROOT` to an independent checkout of
`Nanofaas/nanofaas-functions`. Initialize its SDK submodule before building.
Point `NANOFAAS_ROOT` at the platform checkout that owns Compose, not the
standalone Rust server. Select the corresponding prebuilt image. These
commands preview the same scenario without starting containers.

```bash
for demo in local-demo local-demo-rust; do
  NANOFAAS_ROOT=/path/to/nanofaas \
  NANOFAAS_CONTROL_PLANE_IMAGE=nanofaas/$demo/control-plane:local \
  NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions \
    uv run --package nanolab nanolab plan handler-envelope-container.yaml
done
```

The catalog must list the families in `catalog.yaml`. Each implementation
supplies a `deploy.yaml`. A generic family name becomes the full runtime key
when registering a function, so variants can run together. Local builds
keep local registry tags even when deployment defaults refer to remote images.
Implementation payloads override family cases by filename. Benchmark corpora
and raw requests without an expected result do not supply async checks.

For local container validation, set
`functionImages: {word-stats-java: registry.example/word-stats:tested}`
to use an existing image for that function. Other selected functions still
build from source. NanoLab pushes a shared tag under `127.0.0.1:5000/` once
and uses external references and digests without pushing them. Use the
catalog key for each selected function. Recipe profiles cannot override images.

### Kubernetes validation with the platform

Point `NANOFAAS_ROOT` at the platform checkout containing the chart and
`bom.yaml`. For both Minikube and Multipass, set `NANOFAAS_FUNCTIONS_ROOT`
to a clean checkout at `sources.functions.rev` from that BOM. NanoLab reads
function metadata and payloads there. The Gradle plugin resolves the build
inputs independently on the worker. The worker must be able to fetch the
BOM URLs. A source override on the host does not configure the VM.

```bash
for env in local multipass; do
  for scenario in deployment-lifecycle-k8s deployment-lifecycle-k8s-native; do
    NANOFAAS_ROOT=/path/to/nanofaas \
    NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions \
      nanolab plan "$scenario.yaml" --environment "$env.yaml"
  done
done
```

These previews do not acquire a VM. The Java JVM and native profiles each
include word-stats and the JVM warm-echo queue probe. Custom Kubernetes
validation profiles must declare the same probe as a Java service with an
image. See the [recipe requirements](packages/nanolab/src/nanolab/assets/presets/recipes/README.md).

### Standalone catalog consumers

Scope `NANOFAAS_FUNCTIONS_ROOT` to the command using it. It selects the
catalog independently of the checkout that owns the server, CLI or Compose
file. Use a clean checkout at the BOM revision for remote and recipe builds.

| Workflow | Source of functions and payloads |
| --- | --- |
| Local container validation and load tests without a recipe | Standalone catalog. Load tests read `functions/<family>/payloads/performance-<profile>.json`. Select a control-plane image with the modules the workload requires. |
| CLI from source, container or Kubernetes without a recipe | Standalone catalog. Keep `NANOFAAS_ROOT` on Java for the CLI and local server build. For provisioned Kubernetes set `NANOFAAS_PLATFORM_ROOT` to the platform checkout for Helm. NanoLab copies the compiled Java CLI separately and reads the server and catalog tags independently from `release/images.yaml`. The server uses `-jvm` for the runtime-config admin API. |
| Kubernetes load tests, offload load tests and idle reactivation without a recipe, on virtual machines | Standalone catalog. Keep `NANOFAAS_ROOT` on Java, which the machine builds, and set `NANOFAAS_PLATFORM_ROOT` to the platform checkout: NanoLab copies its Helm chart beside the sources. |
| Container validation and load tests, Kubernetes and containerd validation with platform recipes | Clean catalog matching the platform BOM. Containerd also needs the pinned Java source. |
| [Azure Rust calibration](docs/azure-rust-calibration.md) | Explicit `--functions-root` and its SDK submodule. |
| Platform distribution and CLI with `--distribution` | Verified distribution and matching profile inputs. No source catalog required. |

These are offline previews. The CLI builds the server from the Java checkout
when run. The load test uses the Compose project from the platform checkout and
builds the control plane from `NANOFAAS_JAVA_ROOT`. To run an existing image
instead, set `NANOFAAS_CONTROL_PLANE_IMAGE`, which takes precedence.

```bash
NANOFAAS_ROOT=/path/to/nanofaas-control-plane-java \
  NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions \
  nanolab plan cli-contract-container.yaml
NANOFAAS_ROOT=/path/to/nanofaas \
  NANOFAAS_JAVA_ROOT=/path/to/nanofaas-control-plane-java \
  NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions \
  nanolab plan concurrency-cycle-container.yaml
```

Catalog builds resolve each project's wrapper or preparation script and Docker
context. Artifact contracts freeze the catalog and its SDK before building.
Managed VMs fetch the selected public catalog commit into `~/nanolab-catalog`.
An external load generator needs the same tree there. Payloads live under
`functions/<family>/payloads` and oracles under `functions/<family>/tests`.
Check each soak preset's platform and provenance requirements
before using it. Planning does not establish that an image is publishable.

### Rootless containerd validation

The platform path for `deployment-lifecycle-containerd.yaml` uses the same
two checkouts plus `NANOFAAS_JAVA_ROOT`. NanoLab reads the dependency list
at the exact Java commit in the BOM via Git. It leaves the working tree alone.
The VM starts the verified JVM distribution with a bundled systemd launcher.
See the [containerd prerequisites](packages/nanolab/src/nanolab/assets/presets/recipes/README.md#rootless-containerd).

Offline planning works with the initial platform candidate. A real platform
run requires a published Gradle plugin with containerd Maven delegation and
reachable BOM URLs. The 0.1.11 pin is blocked before provisioning. Historical
Java runs keep their original launcher and dependency selection.

## CI gate

`.github/workflows/ci.yml` runs on every push and pull request against
`main`. A push can reuse a successful same-repository PR run when the merge
tree, base revision and head revision match. Documentation-only changes still
run the checks. The NanoLab job spreads its pure tests over
four processes on the same runner. Every part must pass and produce coverage
before the source contracts append to the combined report. Run them
locally with
`uv run --locked --all-packages --all-groups bash scripts/test-pure.sh nanolab`.

The source checks, plans, CLI smoke test and recipe validation use
`Nanofaas/nanofaas` at `9a4f4374aba6ca486bfa3713232b247fd14923dc`.
The setup action reads the Java and functions revisions from its BOM and
checks the initialized SDK against the same BOM. The inventory test compares
42 implementations and nine benchmark corpora to frozen migration digests.
The separate recipe job reads the functions and SDK pins from the platform BOM,
previews local and remote plans and runs `validateRecipe` for all eight generated
module-cost profiles. On pull requests it reuses unchanged static presets only
when the exact base commit passed CI on main and the workflow, actions and
workspace dependency inputs match. A new platform pin, missing history or
unavailable CI evidence triggers full validation.
Smoke and recipe validation share Gradle dependencies and wrapper distributions
keyed by platform revision, JDK and runner architecture. On a miss, the preparation
job starts from the previous cache and resolves dependencies for the pinned BOM.
It retries HTTP 429 once before either consumer starts. Verified merges also
populate the main cache because other PRs cannot read a PR's cache.
Forks can read the cache without running Java preparation. Fresh dependencies
and BOM checkouts still need network access.
The local examples below allow Gradle to populate an empty cache.
The checkout uses the job's read-only token and disables credential persistence.
Pull requests from forks skip the Java checkout and source-dependent steps.
To reproduce the gate locally, run the commands below against a local
nanoFaaS checkout.

```bash
export NANOFAAS_ROOT=/path/to/nanofaas-control-plane-java
export NANOFAAS_JAVA_ROOT="$NANOFAAS_ROOT"
export NANOFAAS_PLATFORM_ROOT=/path/to/nanofaas
export NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions
export NANOFAAS_SDKS_ROOT="$NANOFAAS_FUNCTIONS_ROOT/.nanofaas/sdk"

uv lock --check
uv sync --locked --all-packages --all-groups

uv run --locked --all-packages --all-groups pytest -c packages/nanolab/pyproject.toml packages/nanolab/tests --cov-config=packages/nanolab/pyproject.toml
uv run --locked --all-packages --all-groups pytest -c packages/tui-toolkit/pyproject.toml packages/tui-toolkit/tests

uv run --locked --all-packages --all-groups ruff check packages
uv run --locked --all-packages --all-groups basedpyright --project packages/nanolab
uv run --locked --all-packages --all-groups basedpyright --project packages/tui-toolkit

uv run --locked --all-packages --all-groups lint-imports --config packages/nanolab/.importlinter --no-cache
uv run --locked --all-packages --all-groups lint-imports --config packages/tui-toolkit/.importlinter --no-cache

# The same hooks a developer runs on commit: ruff format, bandit and the
# generic file-hygiene checks live here, not in the commands above.
uv run --locked --all-packages --all-groups pre-commit run --all-files

uv build --all-packages --out-dir dist

uv venv .wheel-smoke
uv pip install dist/*.whl --python .wheel-smoke/bin/python
.wheel-smoke/bin/python -c "import nanolab, sonata_tasks, tui_toolkit"
.wheel-smoke/bin/nanolab --help

export NANOFAAS_ROOT=/path/to/nanofaas
export NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions
uv run --package nanolab nanolab plan deployment-lifecycle-container.yaml --environment local.yaml
uv run --package nanolab nanolab plan deployment-lifecycle-k8s.yaml --environment local.yaml
uv run --package nanolab nanolab plan deployment-lifecycle-k8s.yaml --environment multipass.yaml
"$NANOFAAS_ROOT/gradlew" -p "$NANOFAAS_ROOT" validateRecipe -Precipe="$PWD/packages/nanolab/src/nanolab/assets/presets/recipes/validate-container-jvm.yaml"
"$NANOFAAS_ROOT/gradlew" -p "$NANOFAAS_ROOT" validateRecipe -Precipe="$PWD/packages/nanolab/src/nanolab/assets/presets/recipes/validate-container-native.yaml"
"$NANOFAAS_ROOT/gradlew" -p "$NANOFAAS_ROOT" validateRecipe -Precipe="$PWD/packages/nanolab/src/nanolab/assets/presets/recipes/validate-k8s-jvm.yaml"
"$NANOFAAS_ROOT/gradlew" -p "$NANOFAAS_ROOT" validateRecipe -Precipe="$PWD/packages/nanolab/src/nanolab/assets/presets/recipes/validate-containerd-jvm.yaml"
"$NANOFAAS_ROOT/gradlew" -p "$NANOFAAS_ROOT" validateRecipe -Precipe="$PWD/packages/nanolab/src/nanolab/assets/presets/recipes/loadtest-container-jvm.yaml"
# Full Docker lifecycle E2E (requires Docker):
uv run --package nanolab nanolab run deployment-lifecycle-container.yaml --run-dir "runs/recipe-jvm-local"
uv run --package nanolab nanolab run deployment-lifecycle-container-native.yaml --run-dir "runs/recipe-native-local"
# Kubernetes lifecycle E2E (requires running Docker-driver Minikube):
uv run --package nanolab nanolab run deployment-lifecycle-k8s.yaml --run-dir "runs/recipe-k8s-local"
# Explicit Multipass uses the same scenario and builds inside the VM:
uv run --package nanolab nanolab run deployment-lifecycle-k8s.yaml --environment multipass.yaml --run-dir "runs/recipe-k8s-multipass"
```

Nothing in this gate should modify `uv.lock`; if it does, run `uv lock` and
commit the updated lockfile separately.

## Verify a platform distribution

[NanoFaaS](https://github.com/Nanofaas/nanofaas/blob/main/docs/release.md) owns versioning, image publication, signing, SBOMs and Helm packaging. NanoLab checks a worker distribution and can produce a QR qualification report.

### Use an existing platform distribution

On the trusted platform checkout, export the inputs from the commit used by
the build. Obtain that commit independently of the distribution you want to
check. Transfer the export separately from the worker output.

```sh
set -eu
platform=/work/nanofaas-platform
inputs=/work/release-inputs
revision=$(git -C "$platform" rev-parse HEAD)
mkdir "$inputs"
git -C "$platform" archive "$revision" bom.yaml recipes/release/jvm.yaml \
  recipes/cli-contract-java.yaml recipes/cli-contract-rust.yaml | tar -x -C "$inputs"
printf '%s\n' "$revision" > "$inputs/platform-revision"
```

On the target worker, keep `distribution.json` beside its files in their
original layout. Supply the original recipe relative to the export root.
Use the architecture and tag from the build request.

```sh
set -- --profile-root /work/release-inputs --profile recipes/release/jvm.yaml \
  --architecture amd64 --tag v0.25.0-amd64-jvm \
  --distribution /work/release-jvm/distribution.json
nanolab distribution plan "$@"
nanolab distribution run "$@"
```

`plan` checks the report, revision, recipe, component sources against the
exported BOM, and file checksums offline. `run` also inspects each local
Docker tag for Linux, architecture and image ID. Both print the same JSON
summary on success. Keep the command and exit status with the summary to
record whether Docker was checked. This local check never starts containers
or publishes images. It expects trusted build outputs with local image IDs.
An invalid distribution stops the command. Restore the original files or
load the exact worker images before trying again.

### Request a platform build explicitly

Use a clean platform checkout as the profile root and configure the build
environment as described by that platform revision. A plain plan reads
the request. Add `--validate` to delegate validation to Gradle. A build
uses the platform's `assembleRecipe` once in an isolated checkout and
verifies its output through the same distribution checks.

```sh
set -- --profile-root /work/nanofaas-platform --profile recipes/release/jvm.yaml \
  --architecture amd64 --tag v0.25.0-amd64-jvm
nanolab distribution plan "$@"
nanolab distribution run "$@" --build --output /work/new-jvm
```

Choose a new directory outside the checkout and unoccupied image tags on
the native worker. Use `--distribution` to reuse an earlier build.
After Gradle starts it has a four-hour timeout. NanoLab stages files in
the destination's parent and moves the directory into place after verification.
A failed build may still leave local Docker tags. Inspect them before retrying,
or use an unused tag. NanoLab never deletes a pre-existing image.

### Qualify a distribution with QR

Use `distribution run --qualify` on a trusted distribution. Both the local and Spot
paths first check all files and Docker tags on the build worker. Each invocation
tests a single architecture and profile. The JVM, native and Rust release
profiles include a server image and one QR function. The default profile
ships a file-only server and supports ordinary verification only.

```sh
set -- --profile-root /work/release-inputs --profile recipes/release/jvm.yaml \
  --architecture amd64 --tag v0.25.0-amd64-jvm \
  --distribution /work/release-jvm/distribution.json --qualify
nanolab distribution run "$@" > qualification.json
```

The probe takes both image IDs from the verified distribution in memory.
It starts them on a private Docker network with loopback ports, waits for
readiness, registers QR in EXTERNAL mode and checks the invocation envelope
and PNG. It uses the same pinned QR payload as experiments 01 and 02
without loading either experiment's scenario.
The Rust function must also match its frozen PNG hash. The probe removes its
containers and network on exit. It never mounts the worker's Docker socket.
The JSON summary records the image IDs, payload and PNG hashes and provider.
Require a successful exit before using it. Publishing is a separate operation.

Add `--benchmark-requests 50` for 50 serial invocations after the smoke test.
The benchmark reports correct responses per second and p50/p95 in milliseconds.
It fails if any answer differs from the first PNG. Use the experiment workflows
for capacity measurements under offered load.

For Azure, copy [the Spot example](packages/nanolab/src/nanolab/assets/presets/environments/azure-qualification-spot.yaml.example)
and set your resource group, SDK credentials, SSH key and available OS image.

```sh
nanolab distribution run "$@" --environment /work/spot.yaml > qualification-spot.json
```

Only the probe moves to Azure. NanoLab transfers the two local images and
checks their IDs on a fresh native VM (`stack` for AMD64, `arm-builder` for
ARM64). The VM runs the same probe and is torn down on success or failure.
This incurs Azure costs. An occupied VM name, a supplied host or a non-Spot
Azure configuration is refused. A local lock prevents overlapping runs
and teardown for the same resource group and VM name under the same user
on this host. Use distinct VM names across hosts. Reuse `--distribution`
after eviction or a failed smoke test to avoid another build.

For Rust, use a platform commit that includes `recipes/release/rust.yaml`.
Export that recipe and use the exact worker tag, such as `vX.Y.Z-arm64-rust`.
Before building, run `cargo fetch --locked` and
`cargo fetch --locked --manifest-path tools/architecture/Cargo.toml` in the
Rust checkout pinned by the platform BOM. Keep Cargo on the Gradle PATH.


## Roadmap

See the historical [recipes v2 roadmap](docs/recipes-roadmap.md) for earlier NanoLab
workflow migrations and validation goals.

## Local SonarQube analysis

With Docker running and `sonar-scanner` installed (`brew install sonar-scanner`
on macOS), scan both local workspace packages with:

```bash
./scripts/sonar.sh
```

The script starts an ephemeral SonarQube Community container on
`127.0.0.1:9000`, analyses `packages/nanolab/src` and
`packages/tui-toolkit/src` together with their
test trees, then prints the open issue counts. It leaves the server running so
the findings remain browsable and writes their complete API response to
`.scannerwork/issues.json`. Use `./scripts/sonar.sh --rm` to remove the server
after the scan, or `./scripts/sonar.sh --dry-run` to inspect the scanner command.

### Using a newer nanoFaaS checkout

CI always pins `NANOFAAS_ROOT` to the nanoFaaS commit recorded above, so the
gate stays reproducible. For local development against a newer nanoFaaS
checkout (e.g. picking up source changes that haven't been re-pinned yet),
just point `NANOFAAS_ROOT` at that checkout instead:

```bash
NANOFAAS_ROOT=/path/to/newer/nanofaas uv run --package nanolab nanolab plan deployment-lifecycle-container.yaml
```

Bumping the pin used by CI means updating both the `ref:` in
`.github/actions/setup-workspace/action.yml` and the commit noted in this
README; `test_readme_quotes_the_nanofaas_commit_ci_actually_pins` fails if you
change one and forget the other.

Single-version memory soak: see the [operator guide](docs/soak.md) for presets,
shipped P24 policy, and current readiness limits. The canonical ARM64 P24 container
preset now selects `soak-container-p24-jvm.yaml`; native image publication and
runtime probes are verified, while diagnostic/prerequisite readiness and P24
qualification remain incomplete.

Control-plane heap analysis: see the [operator guide](docs/heap-analysis.md) for the public command, timeline, resource bounds, and how to read the result. It is a diagnostic, not a P24 measurement.

## Runtime comparison with recipes

[Rust QR comparisons](docs/rust-qr-comparisons.md) use the Experiment 01 and
Experiment 02 protocols with standard and optimized Rust control planes.

See [benchmark campaigns](docs/benchmark-campaigns.md) for k6 load profiles,
paired baseline statistics and the JSON comparison report.
See [local Rust measurements](scripts/rust/README.md) for footprint, queue,
timer, concurrency, catalog and keyed retry workloads.

`./nanolab.sh compare` publishes reusable comparison recipes on the measured VM
and verifies images and scheduling before load. See the [usage and resume
contract](packages/nanolab/README.md#recipe-runtime-comparison),
[profiles](packages/nanolab/src/nanolab/assets/presets/recipes/README.md) and
[migration roadmap](docs/recipes-roadmap.md).

Packaged function body/status/callback and watchdog qualification is documented
in [artifact contracts](docs/artifact-contracts.md).

## Resource and lifecycle calibration

`nanolab calibrate run CONFIG --run-dir DIR --nanofaas-root ROOT` measures
managed warm-container CPU, memory, concurrency and congestion, then observes
cold activation and automatic scale-to-zero. `nanolab calibrate analyze DIR`
recomputes training fits and independent validation errors from saved evidence.
See the [calibration protocol and limitations](docs/concurrency-calibration.md).

The dedicated [Azure Rust calibration workflow](docs/azure-rust-calibration.md) uses
two Azure Spot VMs provisioned by the existing OpenTofu provider, the five Rust
one-shot workloads, managed concurrency, and independent validation errors.
