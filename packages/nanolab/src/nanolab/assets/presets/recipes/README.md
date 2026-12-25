# NanoFaaS recipe profiles

These reusable NanoFaaS recipes describe builds; NanoLab scenarios describe how
to deploy and test them. Keep generated distributions and run evidence out of
this directory.

| Profile | Control plane | Function | Purpose |
| --- | --- | --- | --- |
| `cli-contract-k8s-jvm.yaml` | JVM, Kubernetes provider, build metadata, runtime config | Java JVM word-stats | Local JVM/native CLI contract and parity qualification |
| `validate-container-jvm.yaml` | JVM, container provider, build metadata | Java JVM word-stats | JVM container lifecycle validation |
| `validate-container-bash.yaml` | JVM, container provider, build metadata | Bash word-stats | Bash container lifecycle validation |
| `validate-container-services-jvm.yaml` | JVM, container provider, build metadata | Java JVM word-stats and warm-echo service | Managed Java service lifecycle validation |
| `validate-container-jvm-service-native.yaml` | JVM, container provider, build metadata | Java JVM word-stats and native warm-echo | Native service with a JVM control plane |
| `validate-container-native-service-jvm.yaml` | Native container builder, container provider, build metadata | Java JVM word-stats and JVM warm-echo | JVM service with a native control plane |
| `validate-container-watchdog.yaml` | JVM, container provider, build metadata | Java JVM word-stats and Dockerfile watchdog | Published watchdog artifact validation |
| `validate-container-native.yaml` | Native container builder, container provider, build metadata | Java native word-stats | Native container lifecycle validation |
| `validate-k8s-jvm.yaml` | JVM, Kubernetes provider, build metadata, sync queue | Java JVM word-stats and warm-echo | Kubernetes lifecycle validation on Minikube or Multipass |
| `validate-k8s-native.yaml` | Native, Kubernetes provider, build metadata, sync queue | Java JVM word-stats and warm-echo | Native Kubernetes API, quota, log and thread validation |
| `validate-k8s-rust.yaml` | Rust release, Kubernetes provider, build metadata, sync queue | Java JVM word-stats and warm-echo | Kubernetes lifecycle validation candidate |
| `validate-containerd-jvm.yaml` | JVM, containerd provider, build metadata | Java JVM word-stats | Rootless containerd lifecycle validation on Multipass |
| `validate-containerd-native.yaml` | Native container builder, containerd provider, build metadata | Java JVM word-stats | Rootless containerd candidate pending Multipass qualification |
| `validate-containerd-rust.yaml` | Rust release, containerd provider, build metadata | Java JVM word-stats | Rootless containerd candidate pending Multipass qualification |
| `loadtest-container-jvm.yaml` | JVM, container provider, autoscaler, async queue, build metadata | Java JVM word-stats | Container autoscaling load test |
| `soak-container-p24-jvm.yaml` | JVM Serial GC/C1, container provider, async queue, build metadata | Java JVM and JavaScript word-stats | Canonical ARM64 P24 image preparation; qualification pending |

All profiles use the repository `127.0.0.1:5000/nanofaas` and single-platform
Docker images. The native profile compiles the control plane and word-stats
inside the container builder. The Kubernetes profile uses `IfNotPresent` so
Minikube can run images loaded from the host; Multipass publishes images to its
VM-local registry. The services profiles cover JVM and native warm-echo with
independent control-plane modes, and the watchdog profile checks the Dockerfile
artifact. Platform plugin 0.1.13 does not publish `registry.platforms` recipes.

## Gradle inputs

Use recipe schema v3 with the [platform checkout and its BOM](../../../../../../../README.md#tests-and-supported-nanofaas-source).
Set `NANOFAAS_ROOT` to the platform and `NANOFAAS_FUNCTIONS_ROOT` to the
clean functions checkout at `sources.functions.rev`. The worker fetches its own
BOM sources. Names such as `recipe-v2-jvm` are stable image tags and build
variants. The distribution format is still v2 and its recipe identity is v3.
For historical runs use the matching NanoLab commit, plugin and source pins.

## Use directly

From a **disposable platform working copy**, with the absolute path to this
NanoLab checkout in `NANOLAB_ROOT`:

```bash
./gradlew validateRecipe \
  -Precipe="$NANOLAB_ROOT/packages/nanolab/src/nanolab/assets/presets/recipes/validate-container-jvm.yaml"

./gradlew validateRecipe \
  -Precipe="$NANOLAB_ROOT/packages/nanolab/src/nanolab/assets/presets/recipes/validate-container-native.yaml"

./gradlew validateRecipe \
  -Precipe="$NANOLAB_ROOT/packages/nanolab/src/nanolab/assets/presets/recipes/validate-k8s-jvm.yaml"

./gradlew validateRecipe \
  -Precipe="$NANOLAB_ROOT/packages/nanolab/src/nanolab/assets/presets/recipes/validate-containerd-jvm.yaml"

./gradlew assembleRecipe \
  -Precipe="$NANOLAB_ROOT/packages/nanolab/src/nanolab/assets/presets/recipes/validate-container-jvm.yaml" \
  -PrecipeTag=recipe-v2-jvm-my-run \
  -PrecipeOutput="$PWD/build/recipes/my-run"
```

`validateRecipe` checks the profile and resolves its components; it does not
build or test the platform. `assembleRecipe` builds images and writes
`distribution.json`. To publish, use `publishRecipe` instead, after starting a
local registry. Publication performs assembly itself, so do not run both commands
as separate steps of the same workflow.

Use a unique `recipeTag` and output directory for each run. The checked-in tag
is only a convenient default for manual use. NanoLab must keep `NANOFAAS_ROOT`
read-only, including Gradle build/cache files, hence the disposable working copy.

## NanoLab integration

`cli-contract-k8s-native-parity.yaml` uses the same frozen source to build the JVM
and native CLI, then qualifies both against one owned JVM Kubernetes deployment.
It requires a running local Docker-driver Minikube profile and a host GraalVM
toolchain for `nativeCompile`. `cliRuntime` also accepts `jvm` and `native` for
independent contract qualification. Each attempt retains artifact hashes, raw
command receipts, parsed observations and the contract/parity proof under
`--run-dir/cli-attempts/<id>/`. Final run metadata must also show successful cleanup.

```bash
./nanolab.sh run cli-contract-k8s-native-parity.yaml --run-dir /tmp/nanolab-cli-parity
./nanolab.sh run cli-contract-k8s-native-parity.yaml --only build-and-verify-jvm-cli \
  --run-dir /tmp/nanolab-cli-build
```

Build-only selection needs no cluster and produces no qualification proof.
The full workflow imports images without publication, owns its namespace and
restores runtime configuration before releasing the platform. Function and
watchdog runtime contracts remain a separate qualification lot.

`deployment-lifecycle-container.yaml` and
`deployment-lifecycle-container-native.yaml` select the JVM and native profiles.
Each validation workflow runs NanoLab's `PublishRecipeTask`, which calls Gradle
`publishRecipe`: assembly and registry publication in one command. For a local
build without publication, `AssembleRecipeTask` calls Gradle `assembleRecipe`.
The two tasks are alternatives; do not run them in sequence for one distribution.

The recipe task stores the copied profile, staged source, Gradle log and
`distribution.json` under `runs/recipe-<id>/recipe/` by default. The runtime
metadata response and inspected image IDs are saved in `runs/recipe-<id>/`.
`--run-dir` chooses that run directory directly.

`deployment-lifecycle-k8s.yaml` selects the JVM Kubernetes profile;
`deployment-lifecycle-k8s-native.yaml` selects a native control plane with the
container builder. Both recipes include the JVM word-stats function and
the Java service `warm-echo`. For custom validation recipes, include the
`services` entry from [validate-k8s-jvm.yaml](validate-k8s-jvm.yaml).
NanoLab registers the service as `k8s-sync-queue` using the image from
`distribution.json` and verifies the image on the running pods.
See [platform inputs](../../../../../../../README.md#kubernetes-validation-with-the-platform)
for the standalone catalog. Use the same catalog pin for local and VM plans.
With the default local environment, NanoLab checks the active Docker
driver Minikube profile, runs `assembleRecipe` in a staged checkout, loads the
images from the report, and forwards the control-plane API to host
loopback. It creates a namespace for the run and removes it after validation;
it does not create or delete the Minikube cluster. With an explicit Multipass
environment, it stages the same captured inputs in the VM and runs
`publishRecipe` there. Reports, logs and image evidence remain in `--run-dir`.

```bash
export NANOFAAS_ROOT=/path/to/nanofaas
./nanolab.sh run deployment-lifecycle-k8s.yaml \
  --run-dir runs/recipe-k8s-local
./nanolab.sh run deployment-lifecycle-k8s.yaml \
  --environment multipass.yaml \
  --run-dir runs/recipe-k8s-multipass
```

### Rootless containerd

`deployment-lifecycle-containerd.yaml` uses a disposable Multipass VM and
publishes the JVM recipe to its local registry. It checks the running server
metadata, the function image and OCI limits before teardown.

For the platform, use a clean catalog matching `sources.functions.rev`.
For JVM and native control planes, point `NANOFAAS_JAVA_ROOT` at a Git
repository containing `sources.java.rev`. NanoLab reads the committed
`scripts/containerd/dependencies.env` at that revision. Older revisions
use `deploy/containerd-rootless/dependencies.env`. The worker needs access
to the BOM repositories and a published Gradle plugin with containerd Maven
delegation. Match the plugin version in `gradle.properties` and `bom.yaml`.
Version 0.1.11 and earlier cannot run this flow.

```bash
export NANOFAAS_ROOT=/path/to/nanofaas-platform
export NANOFAAS_FUNCTIONS_ROOT=/path/to/nanofaas-functions
export NANOFAAS_JAVA_ROOT=/path/to/nanofaas-control-plane-java
nanolab plan deployment-lifecycle-containerd.yaml --environment /path/to/multipass-containerd.yaml
```

On every platform start the service checks the host-approved report digest
and all control-plane files before launching the JAR or executable. The
validation unit has no soak quotas. A recipe needs a single-platform image
in the VM registry `127.0.0.1:5000`, `containerd-deployment-provider` and
`build-metadata`.

The native and Rust profiles are candidates pending live Multipass validation.
Both require the platform and pinned catalog. Native uses the container builder.
Rust uses the release profile with explicit API and management listeners. Its
worker must already have Cargo and the toolchain pinned in the Rust checkout's
`rust-toolchain.toml`. The base playbook does not install them. Rust skips the
Java provider Maven repository.

For the historical JVM checkout, set `NANOFAAS_ROOT` to Java
at `9cb4b94c` and unset both other variables. This keeps the original Java
service with containerd-java/core and CNI 0.25.0 and libcni-java 0.24.0.

For Java control planes, set the absolute host path to the Maven repository
produced by `scripts/bootstrap-containerd-dependencies.sh` in NanoFaaS. Copy
`packages/nanolab/src/nanolab/assets/presets/environments/multipass-containerd.yaml.example`, set that
path and use the same environment file for planning and execution.

```bash
./nanolab.sh run deployment-lifecycle-containerd.yaml \
  --environment /path/to/multipass-containerd.yaml \
  --run-dir runs/recipe-containerd-multipass
```

### Container autoscaling

`autoscaling-cycle-container.yaml` uses `loadtest-container-jvm.yaml`.
NanoLab publishes one distribution, starts Compose with its control-plane image,
registers the reported function image, then runs the existing k6 and autoscaling
checks. The control-plane image is checked before the load. The function image
is checked immediately after k6, while its container still exists; invoking it
earlier would change the initial scale-to-zero measurement.

```bash
export NANOFAAS_ROOT=/path/to/nanofaas
./nanolab.sh run autoscaling-cycle-container.yaml \
  --run-dir runs/recipe-loadtest-container
```

The run directory retains `recipe/gradle.log`, `recipe/distribution/distribution.json`,
the image identity files, `k6-summary.json`, `metrics/prometheus-snapshot.json`,
`report.html` and `summary.json`.

## Runtime comparison profiles

`comparison-*.yaml` provides nine profiles: JVM Serial/G1 with C1/full tiering,
two Serial JVM variants with one event loop, and native Serial `s`/`3` and G1 `3`.
All control planes contain exactly `k8s-deployment-provider`, `async-queue` and
`build-metadata`. The `comparison-jvm.yaml` distribution also contains JVM Java
and container JavaScript word-stats; `compare` always prepares this distribution
first, including when JVM is not selected for measurement.

Native comparison profiles use the host builder on the measured VM. G1 requires
Oracle GraalVM and records effective JFR monitoring. These profiles have passed
`validateRecipe`; native publication and the complete native matrix remain to be
verified. See [runtime comparison usage and evidence](../../../../../README.md#recipe-runtime-comparison).

## Experiment 01 profiles

`experiment-01-*.yaml` provides seven control planes for one `qr-code-rust`:
core + k8s-deployment-provider with full-tiering JVM and native -O3, and core +
k8s-deployment-provider + async-queue with JVM `-Xint`, C1, full tiering and
native -O2/-O3. Every JVM uses Serial GC and `-Xmx64m`; every profile includes
`build-metadata`, which nanoFaaS requires for the explicit -O2 and which lets
each cell check the running build. Only `experiment-01-core-k8s-jvm-jit.yaml`
declares the Rust QR function. The native profiles fix the 64 MiB heap at build
time with `build.native.maxHeap`, which needs a nanoFaaS revision that has the
field. See [Experiment 01](../../../../../../../docs/experiment-01.md).

## Experiment 02 profiles

`experiment-02-*.yaml` provides the nanoFaaS compositions experiment 02 compares
with other platforms on Docker: P0, the core with `build-metadata` and no queue
or provider, in front of an external endpoint; and P1, the core with
`container-deployment-provider`, `async-queue` and `build-metadata`. Each comes as
a full-tiering JVM build and a native -O3 build, with Serial GC and the same
64 MiB heap as experiment 01. Only `experiment-02-p1-jvm.yaml` declares the Rust
QR function; every configuration, including the function run without a
platform, uses the image it publishes. See
[Experiment 02](../../../../../../../docs/experiment-02.md).

## Bash container validation

`validate-container-bash.yaml` publishes the JVM control plane and the existing
Bash word-stats image. `deployment-lifecycle-container-bash.yaml` selects catalog
function `word-stats-exec`; NanoLab matches catalog runtime `exec` to recipe SDK
`bash` when checking and reading the distribution. Invocation settings remain
those of the catalog function.

```bash
export NANOFAAS_ROOT=/path/to/nanofaas
./nanolab.sh run deployment-lifecycle-container-bash.yaml \
  --run-dir /tmp/nanolab-bash-my-run
```

The workflow uses the same publication, registration, metadata/image checks,
resource inspection and cleanup as JVM container validation. It runs Docker on
the host and needs no VM. The CI recipe validation step includes this profile.
The Docker cycle passed on 30 September 2026 against NanoFaaS `e7914be0`;
evidence is in `/tmp/nanolab-recipe-bash-e2e-20260930/`, with the execution log
at `/tmp/nanolab-recipe-bash-e2e-20260930.log`.

## Java service container validation

`validate-container-services-jvm.yaml` builds and publishes the JVM control plane,
word-stats function and warm-echo service in one recipe. The scenario selects
word-stats through the function catalog; NanoLab also resolves the Java services
declared by the recipe from `services/java/<name>/deploy.yaml` in the catalog. No catalog
entry or new scenario field is needed for services.

```bash
export NANOFAAS_ROOT=/path/to/nanofaas
./nanolab.sh run deployment-lifecycle-container-services.yaml \
  --run-dir /tmp/nanolab-services-my-run
```

This support is limited to local Docker `validate` runs and Java services with
a `DEPLOYMENT` invocation manifest. Missing manifests and conflicting
registration names are rejected. Java services are registered through
the ordinary function API; component selection and image evidence retain
their recipe kind `service`.

The workflow checks build metadata, all three running image IDs, invocations,
container resource inspection, warm-echo's exact echo output and cleanup.
Without declared resource limits, inspection only establishes that the
container exists. CI validates the reusable profile with `validateRecipe`.

The Docker cycle passed on 30 September 2026 against NanoFaaS `e7914be0`.
Evidence is in `/tmp/nanolab-recipe-services-e2e-20260930/`, including
`image-service-warm-echo.json`; the log is
`/tmp/nanolab-recipe-services-e2e-20260930.log`. Mixed JVM/native modes are
covered below; the Dockerfile watchdog uses the artifact verification described
in [watchdog artifact validation](#watchdog-artifact-validation).

## Independent service build modes

The two mixed profiles keep word-stats on the JVM and choose the control plane
and warm-echo modes independently. Native components use `builder: container`,
so the host needs Docker with BuildKit and does not need a local GraalVM.

```bash
export NANOFAAS_ROOT=/path/to/nanofaas
./nanolab.sh run deployment-lifecycle-container-jvm-service-native.yaml \
  --run-dir /tmp/nanolab-jvm-service-native-my-run
./nanolab.sh run deployment-lifecycle-container-native-service-jvm.yaml \
  --run-dir /tmp/nanolab-native-service-jvm-my-run
```

Run these scenarios sequentially: they use the existing local validation ports
and Docker network. The same tasks publish the recipe, compare each component's
reported mode to the profile, verify the running image IDs, invoke both managed
workloads, check warm-echo's exact output, inspect containers and clean up.
CI runs `validateRecipe` on both reusable profiles.

Both Docker cycles passed on 30 September 2026 against the clean NanoFaaS
revision `e7914be0`. Each published one recipe and verified metadata, all three
image IDs, invocations, exact echo output, container inspection and cleanup.
`distribution.json` records the JVM/native modes independently. Native
components record Community GraalVM, Serial GC, optimization 3 and the
container builder; the control-plane metadata reports JVM/C2 or native/3
respectively.

Evidence roots are `/tmp/nanolab-jvm-service-native-e2e-20260930/` and
`/tmp/nanolab-native-service-jvm-e2e-20260930/`, with matching `.log` files
beside them. No NanoLab task implementation changes were needed for these
profiles. This verification does not cover the native runtime comparison
matrix or Oracle G1 builds.

## Watchdog artifact validation

`validate-container-watchdog.yaml` builds and publishes the JVM control plane,
word-stats and the standalone Dockerfile watchdog. Its `sdkEntry: bash` selects `runtimes/watchdog` in the SDK catalog.
Set `NANOFAAS_SDKS_ROOT` to a clean checkout at `sources.sdks.rev`
so the probe can read the pinned Cargo version.

```bash
export NANOFAAS_ROOT=/path/to/nanofaas
./nanolab.sh run deployment-lifecycle-container-watchdog.yaml \
  --run-dir /tmp/nanolab-watchdog-my-run
```

The local `validate` workflow resolves `watchdog/dockerfile` separately from
managed Java services. It runs the published image with `--version`, compares
the output with the pinned `Cargo.toml` version, checks the stopped container's
image ID against `distribution.json` and requires process exit code zero.
Evidence is saved as `image-service-watchdog.json`, including the expected and
actual versions. Cleanup uses only the container ID returned by this run's
successful create; a name collision leaves the existing container untouched.
The probe reuses Sonata Docker tasks and compensated resources.

Control-plane metadata/image checks, word-stats invocation and image/resource
inspection still use the existing validation cycle. Dockerfile services other
than watchdog remain unsupported by this workflow. This probe verifies the
published binary artifact; HTTP, STDIO, FILE and supervision behavior require
the separate watchdog runtime tests.

The full Docker cycle passed on 30 September 2026 against clean NanoFaaS
`e7914be0`: one publication, three image identities, watchdog version `0.22.0`
and exit code zero, platform invocation and cleanup. CI validates the profile.
Evidence is in `/tmp/nanolab-recipe-watchdog-e2e-20260930/`, with log
`/tmp/nanolab-recipe-watchdog-e2e-20260930.log`.

## AMD64 and ARM64 release profiles

The platform repository owns the JVM, native and default release profiles.
Use the [platform release commands](../../../../../../../README.md#amd64-and-arm64-release-recipes)
with the desired target architecture. For the historical Azure workflow
[recover the v2 inputs](../../../../../../../README.md#historical-azure-release)
in a separate scenario directory.


## P24 container preparation

No shipped scenario selects `soak-container-p24-jvm.yaml` since 25 December 2026:
with the split repositories `memory-soak-sync-container.yaml` builds without it.
Use the scenario loader to resolve both its profile and shipped policy.
One `publishRecipe` builds and publishes the three application images from one
immutable source snapshot. The profile preserves legacy control-plane Serial
GC/C1 and Java function JVM defaults; the strict P24 validator rejects drift.

The v3 preset passes `validateRecipe`. Platform plugin 0.1.13 rejects
`publishRecipe` with `registry.platforms`. Keep the attested Buildx profile
intact. The ARM64 publication and receipt probes below refer to the original build.
Full preparation remains blocked by the undeclared Node diagnostic preload and
missing automatic fault-capable prerequisite coverage. A short smoke or successful
publication cannot qualify P24. See the [P24 verification gates](../../../../../../../docs/soak.md#p24-preparation-verification)
before attempting a multi-hour run.

`comparison-jvm-int.yaml` extends the historical comparison with Serial GC
and `-Xint`, without an explicit heap cap. It reuses the functions published by
`comparison-jvm.yaml`. Select it explicitly with the existing comparison keys;
the original CLI default selection is unchanged. Historical comparison native
recipes use the standard container builder without `maxHeap`.
