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

Point the tooling at a nanofaas checkout before running repository-dependent
commands:

```bash
export NANOFAAS_ROOT=/path/to/nanofaas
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

The CI-tested NanoFaaS source revision is
`9cb4b94ceb1817db6f7645baeb7b0170060e60e2`, which includes one-shot roulette routing, per-function sync
queue limits, the forecast snapshot fixes of Nanofaas/nanofaas#261, the
word-stats runtime contracts read by the B5, B6, module-cost and offload
checkout contracts, one-shot replica lease recovery after a skipped epoch,
nearest-quantum plans (#262), forecast history kept across replica changes
(#263), plans that route until the next activation, and a 10 s lead.
It also includes direct managed dispatch, optional WASM forecasting, and the
Holt and ARI forecasters introduced by
Nanofaas/nanofaas#259 and used by
`one-shot-observe.py prepare --forecast holt|ari`. It builds the recipes with the
published Gradle plugin `io.github.nanofaas.build` 0.1.2 (Nanofaas/nanofaas#258),
resolved from the Gradle Plugin Portal, and includes the one-shot work of
Nanofaas/nanofaas#257: the five Rust one-shot
workloads, forecasting and peer discovery required by the bundled recipes, the
nullable invocation-map fix (`e0c874b9`), terminal execution identity fixes and
the native `maxHeap` recipe field (Nanofaas/nanofaas#256).
Newer revisions can be used when they
preserve the CLI, recipe v2 and managed-container inspection contracts.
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

Without this variable, historical checkouts keep their existing behavior.
Scope it to the validation command. Recipe and remote validation use their
own source staging and reject this override. The variable does not redirect
Azure calibration, release builds or distribution workflows.

## CI gate

`.github/workflows/ci.yml` runs on every push and pull request against
`main`. NanoLab contract tests, plans and smoke checks check out the public
`Nanofaas/nanofaas` at
`9cb4b94ceb1817db6f7645baeb7b0170060e60e2` into `.nanofaas-source` and set
`NANOFAAS_ROOT` to that directory. The contract test job also compares all
42 implementations to `Nanofaas/nanofaas-functions` at
`8715d53a23b027792e575533c5591a182d5b998f`. Set `NANOLAB_TEST_FUNCTIONS_ROOT`
to that checkout to include the comparison in a local test run.
The smoke job validates all checked-in
recipe profiles. The CLI build
populates the Gradle cache, then each profile runs through `validateRecipe`
offline on the same runner. A cold smoke build still needs network access.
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

### Legacy offline catalog inventory

Run the following command with three Git checkouts containing the commits
listed in the platform BOM. Only the Java release matrix is in scope.

```sh
nanolab release plan --bom /work/nanofaas-platform/bom.yaml \
  --nanofaas-root /work/nanofaas \
  --functions-root /work/nanofaas-functions \
  --sdks-root /work/nanofaas-sdks > inventory.json
```

The planner exports each pinned commit to a temporary directory, verifies the
three independent versions, SDK range, gitlink and manifest pins, and checks
both image matrices against the three files in `recipes/release/` at the
platform commit. The BOM and profiles must match that commit byte for byte.
It uses the Java version
for the existing image tags. Local edits and generated files are excluded.
The command does not fetch sources, run Gradle, write versions, provision
VMs or publish images. It ignores `NANOFAAS_FUNCTIONS_ROOT`.

Each group in `architectures` contains the original v3 profile, its SHA-256,
effective tag, registry, architecture, image references, owners and source
contexts. Gradle builds the watchdog from the pinned SDK catalog.
The five Rust handlers share the workload context.
The committed Gradle plugin pins in Java and functions must match the BOM.
Use a single `key=version` line per pin. The offline check rejects ambiguous
declarations and escaped property names.
Schema v3 requires at least plugin 0.1.9. With that version the inventory
lists 11 native catalog images per architecture in `blockedImages`.
[Plugin 0.1.10](https://github.com/Nanofaas/nanofaas-gradle-plugin/issues/11)
supports their required container builder, including Java Lite and warm-echo.
The inventory records known blockers and cannot authorize execution.
The Azure release workflow and `release prepare` still use a complete
historical checkout.

### Assemble one local catalog group

Assembly requires a plugin with static SDK services and architecture evidence.
Published versions through 0.1.10 support inventory only for this workflow.
Use a clean trusted platform checkout with its committed `bom.yaml`. The
other checkouts must contain the pinned commits. Follow the platform's
temporary Git URL mappings while the two control planes still use their
original repository names. Gradle fetches pinned sources and dependencies.
Use JDK 25 and the Node version from the functions catalog's `.node-version`
when the group contains JavaScript.

```sh
nanolab release assemble \
  --platform-root /work/nanofaas-platform \
  --nanofaas-root /work/nanofaas \
  --functions-root /work/nanofaas-functions \
  --sdks-root /work/nanofaas-sdks \
  --architecture arm64 --flavor jvm \
  --output /work/results/arm64-jvm
```

Choose the host and Docker engine's native architecture (`amd64` or
`arm64`) and a single group. The JVM group builds nine images. The native
group builds twelve. The default group
builds 33, including the SDK watchdog, and exports the JVM server as a file.

Each invocation recomputes the plan, stages the platform and SDK commits
separately, and calls the platform's `assembleRecipe`. Use a new output
directory outside the source trees. Existing target tags stop the build.
A failed attempt can leave local images and diagnostic files. Inspect them
before retrying. Avoid concurrent builds of the same tags on one engine.

A successful command prints the path to `receipt.json`. It records the
commits, input and report checksums, and Docker image IDs after verifying
the original platform profile, `assembly/distribution.json`, its files and every local tag.
These IDs apply only to the local engine. The command performs no push,
deployment, version change or Azure operation.

### Legacy release profiles for release prepare

Each native release VM assembles three reusable profiles from
[`packages/nanolab/src/nanolab/assets/presets/recipes`](packages/nanolab/src/nanolab/assets/presets/recipes):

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

See the [recipes v2 roadmap](docs/recipes-roadmap.md) for the next NanoLab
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
