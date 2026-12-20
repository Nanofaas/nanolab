# nanolab

`Nanofaas/nanolab` is the standalone home for the operational tooling extracted
from nanofaas. It contains two local Python workspace members:

- `packages/nanolab`: the nanofaas operations CLI and supporting tooling
- `packages/tui-toolkit`: shared terminal UI components

Sonata (`sonata-engine` and `sonata-tasks`) is a pinned, published dependency.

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

The previous checkout directories (`scenarios-v2`, `recipes`, `environments`)
are replaced by preset names or explicit operator paths. For example,
`nanolab plan scenarios-v2/deployment-lifecycle-container.yaml` becomes
`nanolab plan deployment-lifecycle-container.yaml`. Custom configurations and
their sibling recipe/payload files remain ordinary operator-owned inputs.

## Tests and supported NanoFaaS source

The CI recipe job selects [the platform at 63d56df](https://github.com/Nanofaas/nanofaas/tree/63d56dff12cab5de686d8a04a6f57ab8abbbc467)
and published plugin `0.1.13`. The plugin delegates control-plane and workload
selections to repositories pinned by the BOM. Use the functions checkout’s
`.node-version` for JavaScript SDK archives and Linux for native host builders.
NanoLab requires Gradle recipe v3. In `distribution.json` the report stays at
`schemaVersion: 2` and the nested `recipe.schemaVersion` must be 3.
Reproduce historical inputs with the original NanoLab, sources and plugin.

The Java source revision used for non-recipe CI contracts is
`9cb4b94ceb1817db6f7645baeb7b0170060e60e2`, which includes one-shot roulette routing, per-function sync
queue limits, the forecast snapshot fixes of Nanofaas/nanofaas-control-plane-java#261, the
word-stats runtime contracts read by the B5, B6, module-cost and offload
checkout contracts, one-shot replica lease recovery after a skipped epoch,
nearest-quantum plans (#262), forecast history kept across replica changes
(#263), plans that route until the next activation, and a 10 s lead.
It also includes direct managed dispatch, optional WASM forecasting, and the
Holt and ARI forecasters introduced by
Nanofaas/nanofaas-control-plane-java#259 and used by
`one-shot-observe.py prepare --forecast holt|ari`. That historical checkout used the
published Gradle plugin `io.github.nanofaas.build` 0.1.2 (Nanofaas/nanofaas-control-plane-java#258),
resolved from the Gradle Plugin Portal, and includes the one-shot work of
Nanofaas/nanofaas-control-plane-java#257: the five Rust one-shot
workloads, forecasting and peer discovery required by the bundled recipes, the
nullable invocation-map fix (`e0c874b9`), terminal execution identity fixes and
the native `maxHeap` recipe field (Nanofaas/nanofaas-control-plane-java#256).
Newer revisions can be used when they
preserve the CLI and managed-container inspection contracts.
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
  NANOFAAS_ROOT=/path/to/nanofaas-platform \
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
    NANOFAAS_ROOT=/path/to/nanofaas-platform \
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
file. Leave it unset to reproduce a historical Java source run.

| Workflow | Source of functions and payloads |
| --- | --- |
| Local container validation and load tests without a recipe | Standalone catalog. Load tests read `functions/<family>/payloads/performance-<profile>.json`. Select a control-plane image with the modules the workload requires. |
| CLI from source, container or Kubernetes without a recipe | Standalone catalog. Keep `NANOFAAS_ROOT` on Java for the CLI and local server build. Provisioned Kubernetes still needs the chart in that checkout and uses published images at its version. |
| Container validation and load tests, Kubernetes and containerd validation with platform recipes | Clean catalog matching the platform BOM. Containerd also needs the pinned Java source. |
| [Azure Rust calibration](docs/azure-rust-calibration.md) | Explicit `--functions-root` and its SDK submodule. |
| Platform release and CLI with `--distribution` | Verified distribution and matching profile inputs. No source catalog required. |

These are offline previews. The CLI builds the server from the Java checkout
when run. The load test uses the Compose project from the platform checkout.

```bash
NANOFAAS_ROOT=/path/to/nanofaas-control-plane-java \
  NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions \
  nanolab plan cli-contract-container.yaml
NANOFAAS_ROOT=/path/to/nanofaas-platform \
  NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions \
  nanolab plan concurrency-cycle-container.yaml
```

Keep the historical Java checkout for workflows that still build or stage
the whole source tree. These include image and artifact-contract builds,
CLI containerd, remote load tests, one-shot campaigns,
offload, idle reactivation, module cost and soak. They still use bundled
Gradle projects, Dockerfiles or `functions/test-data`. Keep the Java fixture
for their CI contracts and the 42-key inventory comparison until replacement
inputs cover them. These dependencies still limit full execution of some
experiments even when their generated recipes validate on the platform.
Platform plugin 0.1.13 rejects publication with `registry.platforms`. The
multiarch and attested soak presets can be validated but cannot be published
through this platform version. Retain the original provenance requirements.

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
`main`. NanoLab contract tests, plans and smoke checks check out the public
`Nanofaas/nanofaas-control-plane-java` at
`9cb4b94ceb1817db6f7645baeb7b0170060e60e2` into `.nanofaas-source` and set
`NANOFAAS_ROOT` to that directory. The contract test job also compares all
42 implementations to `Nanofaas/nanofaas-functions` at
`8715d53a23b027792e575533c5591a182d5b998f`. Set `NANOLAB_TEST_FUNCTIONS_ROOT`
to that checkout to include the comparison in a local test run.
The separate recipe job reads the functions and SDK pins from the platform BOM,
previews local and remote plans and validates every preset with `validateRecipe`.
A fresh worker needs network access to populate Gradle and the BOM checkouts.
The local examples below allow Gradle to populate an empty cache.
The checkout uses the job's read-only token and disables credential persistence.
Pull requests from forks skip the Java checkout and source-dependent steps.
To reproduce the gate locally, run the commands below against a local
nanoFaaS checkout.

```bash
export NANOFAAS_ROOT=/path/to/nanofaas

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

export NANOFAAS_ROOT=/path/to/nanofaas-platform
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

## AMD64 and ARM64 release recipes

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
  --architecture amd64 --tag v0.24.0-amd64-jvm \
  --distribution /work/release-jvm/distribution.json
nanolab release plan "$@"
nanolab release run "$@"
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
  --architecture amd64 --tag v0.24.0-amd64-jvm
nanolab release plan "$@"
nanolab release run "$@" --build --output /work/new-jvm
```

Choose a new directory outside the checkout and unoccupied image tags on
the native worker. Use `--distribution` to reuse an earlier build.

### Historical Azure release

The Azure workflow uses the old monorepo and v2 recipes. For that workflow
only, use a separate Java checkout at `pre-multirepo-2026-12-18`. Keep the
historical inputs outside the installed presets. From a NanoLab checkout
with the archived commit available, create a new scenario directory.

```sh
set -eu
legacy=4ede8708cfc05500a34c19efd0f4fee5b865cf9f
presets=packages/nanolab/src/nanolab/assets/presets
release_dir=$(mktemp -d)
mkdir "$release_dir/recipes"
git archive "$legacy:$presets/recipes" 'release-*.yaml' |
  tar -xf - -C "$release_dir/recipes"
git archive "$legacy:$presets/scenarios" release.yaml autoscaling-cycle-k8s.yaml |
  tar -xf - -C "$release_dir"
printf '%s\n' "$release_dir/release.yaml"
```

Use the printed scenario path for the historical `nanolab run` workflow.
Set its version to the one committed by `nanolab release prepare` in the
separate Java checkout. Keep the benchmark scenario alongside it and the
six files in the adjacent `recipes/` directory. Missing recipes stop
preflight before VM acquisition. The platform commands above need neither
this directory nor Azure credentials.

| Profiles (one per architecture) | Images with functions `8715d53` | Build policy |
| --- | ---: | --- |
| `release-{amd64,arm64}-jvm.yaml` | 9 per architecture | JVM G1/C2: control plane, Java functions and warm-echo |
| `release-{amd64,arm64}-native.yaml` | 12 per architecture | Oracle/O3/G1/JFR for Spring; Community/O3/serial for Java-lite |
| `release-{amd64,arm64}-default.yaml` | 33 per architecture | Bash, Go, JavaScript, Python, Rust and watchdog Dockerfiles |

The default control plane is an artifact only. All six profiles select the
same eleven explicit modules and receive the guarded release version as their
tag. The frozen archive and profiles define 54 images per architecture.

Both assembly phases use an owned Buildx builder with local loading. Separate
staging phases verify local IDs before pushing to the stack registry. ARM64
assembly needs no registry tunnel; ARM64 push and smoke acquire it. Retained
profiles, source inventory, builder facts, complete logs and raw reports live
under `<run-dir>/releases/<version>/recipe-evidence/<architecture>/`. Resume
verifies retained files and each local image on its owning VM.

CLI boundaries are `--until build-arm64-images` (assembly only),
`--until push-arm64-images-to-local-registry` (also staging push), and
`--until test-arm64-images` (also smoke, before public publication/signing).
Journals from the previous combined ARM build/push DAG fail topology validation;
use a new `--run-dir` to rerun the genuine source tests and benchmark gates.
Existing journals are preserved. Source tests, the three benchmarks, regression,
publication and signing retain their order and policies.

**Verification status (2 October 2026):** all six pinned `validateRecipe` checks,
local tests and executable preflight pass. The real canonical run reached stack
VM acquisition, where Azure rejected network resource creation twice (including after renewed login) with
`401 RequestDisallowedByAzure` because MFA was required. No image assembly,
benchmark or ARM smoke ran. Native ARM64 capability, the isolated staging/runtime
slice and real resume remain incomplete; AMD64 qualification is independently
pending. These migrations are not release-qualified. Evidence is retained under
`/tmp/nanolab-release-arm64-verification/`; see the
[ARM64 plan](docs/archive/plans/2026-10-02-release-arm64-recipes.md) and
[AMD64 plan](docs/archive/plans/2026-10-01-release-amd64-recipes.md).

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
