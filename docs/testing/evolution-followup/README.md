# Heap, runtime metrics and CLI follow-up

Local NanoLab work after `f954a938e9ee3b76a000285e50334849d4120f09`. The [original protocol](../evolution-20261223/protocol.md), historical failures and 51 mandatory obligations remain in force. This follow-up covers three previously identified problems. It does not certify the full matrix or performance equivalence.

## Heap analysis

The previous JVM path failed because the function build context lived outside the isolated control-plane workspace. The contract plan and diagnostic builds now use the same `stage_catalog` operation. Each function receives a separate clean checkout at the selected revision with the SDK pinned by the catalog. Control-plane sources remain in the original snapshot workflow. NanoLab binds contexts and preparation commands to the isolated tree and distinguishes host Gradle compilation from Node compilation in Docker. The requested and instrumented fingerprints are recorded separately.

| Real JVM preset | Warmup errors / offered | Steady errors / offered | Baseline / final HPROF bytes | Build receipts matching requested recipe |
| --- | --- | --- | --- | --- |
| [Checkpoint](heap-result-1.json) | 5 / 24,001 | 0 / 180,002 | 52,073,588 / 48,019,052 | 1/3 |
| [Final wheel](heap-result-2.json) | 1 / 24,002 | 0 / 180,001 | 52,735,095 / 48,026,480 | 3/3 |

**JVM PASS** under the unchanged preset. Both warmups failed their k6 threshold with exit 99. The workload verdict evaluates the 900-second steady phase. Neither phase dropped iterations. The cause of the warmup errors remains unverified. Separate GC commands confirmed full collection before both dumps. MAT ran after deployment release. Dump hashes were recomputed locally. Only digests and sizes are included here because dumps and MAT contents may expose sensitive data. Image IDs matched the frozen build digests on live containers. The [checkpoint receipt regression](heap-receipt-red.log) led to preserving the originally requested recipe fingerprint before rebinding. Heap sizes alone do not establish a memory trend.

**Rust BLOCKED** for equivalent heap analysis. [Diagnostic PASS](heap-rust-drain.json) on the pinned live standalone process with verified executable, readiness and injected discovery. The JVM session rejected it before attaching a helper and the process was reaped. This probes the admission decision only. No Rust heap workflow is claimed.

## Runtime metrics

[Applicability and regression tests](metrics.md) document how the acquired distribution supplies the server SDK. Unknown identity retains the strict legacy catalogue. [Two existing drain tests](drain-red.log.gz) also caught the absence of an entire request in offline planning. The corrected path allows that case without opting out of any metric.

[Real autoscaling comparison](autoscale.json) on the same module set and word-stats Java function. Both server identity checks, k6, replica verification and all five release steps passed for each implementation. [Independent inspections](containers.json) confirmed removal of the two heap and two autoscaling control-plane containers. The pre-existing BuildKit container remained running.

| Implementation | Workflow | Required gaps before → after | HTTP requests | Median / p95 ms | Requests/s |
| --- | --- | --- | --- | --- | --- |
| Java | PASS | 0 → 0 | 40,897 | 2.877 / 4.752 | 314.48 |
| Rust | FAIL | 19 → 12 | 42,373 | 2.338 / 3.619 | 325.91 |

Both k6 HTTP failure rates were zero. Single runs are descriptive only. Java retained all 70 queries. Rust evaluated 50 and recorded 20 inapplicable Java-specific queries with their original expressions and required flags. The seven previously mandatory exclusions exactly match the difference between the two recorded missing sets. The 12 remaining process, replica snapshot and HTTP queries still fail the run. [NanoLab issue 156](https://github.com/Nanofaas/nanolab/issues/156) tracks the limitation. Compare the archived Prometheus expressions and endpoint evidence before changing any publisher or common contract. No missing value is replaced with zero.

## CLI and OpenAPI

[Latest installed comparison](cli-results.md) and [recorder contract](cli-followup.md). The Java client ran against each verified standalone server from outside the checkout. All seven temporary inputs now have equal pre-launch bytes across baseline and candidate and between implementations. Strict output comparison remains **FAIL** at 15/18 matches within each implementation and 14/18 across implementations. The three generated UUID values, two adapter field presence differences and 114 typed OpenAPI differences remain visible. Establishing which public fields must match requires a platform contract decision. No NanoFaaS files or pins were changed.

## Verification

- [Static quality](quality.log) passed with seven import contracts kept. The [reviewed inventory](../evolution-20261223/traceability-candidate-review.json) binds the exact module changes and retains the prior snapshot. There are still 110 presets, 48 recipes, 19 CLI paths and 307 discovery rows.
- [Pure](checks-pure.log.gz) passed 6,936 + 88 tests with 55 skipped. [Source contracts](checks-source-contracts.log.gz) passed 438 with 3 skipped. Combined coverage reached 87.08%. [Changed modules](coverage.json) cover 567/742 branches (76.42%), previously 538/716 (75.14%).
- [Fixed-scope measurements](metrics-structure.json) compare the preceding candidate, intermediate changes and current tree. Duplicate lines stayed at 980 (94,321 → 94,471 → 94,469 token lines). CC above 15 was 353 → 355 → 353 of 4,228 → 4,234 → 4,236 functions/methods under the existing counter. Maximum CC stayed at 106. Separating catalog pinning removed the intermediate increase. Production SLOC grew 87,856 → 87,997 → 87,995 (+0.16%), selected area 3,654 → 3,661 → 3,663 (+0.25%). Isolation, runtime policy and evidence checks added code. The original reduction targets remain unmet.
- [Wheel hashes](wheels.sha256) and [external revisions](external.json) identify the environment. The latest wheel uses the suffix `drain`. The first JVM run used the editable package. CLI captures distinguish intermediate builds.

## Reproduction on the prepared local host

Use the [pinned revisions](external.json), initialized SDK submodule and original protocol. Build the [wheels](wheels.sha256) with `uv build --all-packages --offline` and install them in a clean environment with the frozen constraints. Use fresh output directories for each command. The source-dependent tests require the Java checkout. The autoscaling recipes require the platform checkout.

```bash
repo=$PWD
export PATH="$repo/.venv/bin:$PATH"
env -u NANOFAAS_ROOT bash scripts/test-pure.sh
export NANOFAAS_FUNCTIONS_ROOT=/tmp/nanolab-evolution-functions
export NANOFAAS_JAVA_ROOT=/tmp/nanolab-evolution-java
export NANOFAAS_PLATFORM_ROOT=/tmp/nanolab-evolution-platform
NANOFAAS_ROOT="$NANOFAAS_JAVA_ROOT" NANOFAAS_SDKS_ROOT="$NANOFAAS_FUNCTIONS_ROOT/.nanofaas/sdk" \
  pytest -c packages/nanolab/pyproject.toml packages/nanolab/tests -m nanofaas \
  --cov-config=packages/nanolab/pyproject.toml --cov-append --cov-report=json:/tmp/checks-combined-coverage.json
python -m nanolab.devtools.quality
python scripts/evolution-traceability.py --check
PYTHONPATH=/tmp/nanolab-metrics python scripts/evolution-metrics.py . --extra-area packages/nanolab/src/nanolab/tasks/loadtest/sampling.py
wheel=/tmp/nanolab-followup-installed-drain
PYTHONPATH="$wheel/lib/python3.12/site-packages:packages/nanolab" python scripts/evolution-heap-rust.py \
  /tmp/nanolab-evolution-standalone-distributions/rust/control-plane/nanofaas-control-plane
export NANOFAAS_SDKS_ROOT=/tmp/nanolab-evolution-sdks
export ORG_GRADLE_PROJECT_nanofaasProtocolSdkDir="$NANOFAAS_SDKS_ROOT"
export ORG_GRADLE_PROJECT_nanofaasProtocolSdkRevision=2dfcf116793a517b6fd3da2fcc9ecfc1dd6412cd
export GRADLE_USER_HOME=/tmp/nanolab-evolution-gradle CARGO_HOME=/tmp/nanolab-evolution-cargo
cd /tmp
NANOFAAS_ROOT="$NANOFAAS_JAVA_ROOT" NANOLAB_WORKSPACE="$(mktemp -d)" \
  "$wheel/bin/nanolab" run memory-heap-analysis-control-plane-container.yaml --environment local.yaml
for preset in autoscaling-cycle-container.yaml "$repo/docs/testing/evolution-20261223/inputs/autoscaling-cycle-container-rust.yaml"; do
  NANOFAAS_ROOT="$NANOFAAS_PLATFORM_ROOT" NANOLAB_WORKSPACE="$(mktemp -d)" \
    "$wheel/bin/nanolab" run "$preset" --environment local.yaml
done
```
