# Standalone CLI differential follow-up — latest drain wheel

**Latest pair complete:** `/tmp/nanolab-followup-installed-drain/bin/nanolab`, cwd `/tmp`, `PYTHONPATH` unset. Java and Rust each passed all 19 workflow tasks; live server identity and independent cleanup passed. Only installed NanoLab Python delta from the prior pair is `plans/loadtest.py`, recorded in `cli-installed-drain-source.json` and verified unchanged after execution. This CLI replay does not characterize the loadtest drain branch itself.

The existing baseline captures were reused. All seven pre-launch `--file` input byte hashes match per implementation and across Java/Rust. Strict output verdict remains **FAIL**, with exact differences retained; no broader parity claim.

| Comparison | Matching / differing outputs | Input bindings | Verdict |
| --- | --- | --- | --- |
| baseline-installed-drain-java | 15 / 3 | 7 PASS | FAIL |
| baseline-installed-drain-rust | 15 / 3 | 7 PASS | FAIL |
| installed-drain-java-rust | 14 / 4 | 7 PASS | FAIL |

`cli-cleanup-installed-drain.json` confirms 8 recorded containers and both owned server processes absent, with no listeners on 18080/18081. Runs were sequential; no overlap with pre-existing heap resources was observed. No global cleanup or code changes.

New raw captures are `cli-capture-installed-drain-{java,rust}`; execution/identity/task receipts are `cli-installed-drain-*`. Inputs passed the existing exact fixture allowlist; outputs were checked for private-key/long bearer-token patterns. Existing capture integrity checks and deterministic comparisons passed. No unit/full suite was rerun for this evidence-only update. The 32-test result below belongs to the preceding implementation validation.

Previous results are preserved byte-for-byte in `cli-results-before-drain.{json,md}.gz`; earlier raw captures and comparisons remain untouched. Baseline→candidate differences remain three generated UUID fields per implementation. Cross-server differences remain the documented OpenAPI values, UUID fields and containerRuntimeAdapter presence; classification does not establish all as normative defects.

## Previous installed-wheel checkpoint (historical)

The following report describes the preceding verified installation and its historical cleanup observation. The drain-wheel checkpoint above supersedes its use of “final”.

# Standalone CLI differential follow-up — completed

**Final installed candidate execution is complete.** Both final workflows passed all 19 tasks, with verified live server artifact identities and independent cleanup. All seven `--file` inputs match the fresh baseline byte-for-byte for each implementation and across Java/Rust. Strict output differential remains **FAIL**; no historical verdict was weakened.

| Comparison | Matching / differing outputs | Exact input bindings | Verdict |
| --- | --- | --- | --- |
| baseline-installed-final-java | 15 / 3 | 7 PASS | FAIL |
| baseline-installed-final-rust | 15 / 3 | 7 PASS | FAIL |
| installed-final-java-rust | 14 / 4 | 7 PASS | FAIL |
| snapshot-installed-final-java | 15 / 3 | 7 PASS | FAIL |
| snapshot-installed-final-rust | 15 / 3 | 7 PASS | FAIL |

## What is now proven

- Final candidate uses `/tmp/nanolab-followup-installed-verified/bin/nanolab`, cwd `/tmp`, with `PYTHONPATH` and external source-root variables unset. Its complete Python source hashes and package versions are in `cli-installed-final-source.json`, verified unchanged after execution.
- Baseline uses the preserved NanoLab archive, imported read-only with bytecode writes disabled. Standalone Java/Rust distributions and the exact same already-present function image are used in both phases. The baseline uses the existing local dependency environment; original dependency-environment identity is not claimed.
- Every `--file` receipt and original byte snapshot is persisted before client launch. Six successful captures (baseline, earlier snapshot candidate and final installed candidate, each Java/Rust) contain 18 commands and seven file bindings each. Four snapshot/baseline runs remain preserved separately from the required final installed pair.
- Raw bytes/EOF are retained in gzip captures. Original JSON mtime order is frozen before copying. Loaders verify raw hashes, receipt linkage and every argument-position binding. Comparison reports reproduce deterministically.

## Remaining exact output differences

Within each implementation, baseline→final differs at three UUID fields: config `changeId` and two `deploymentObjects.invocationTargetInstance` values. They are classified as run-varying identifiers and **remain FAIL**; no new UUID stripping is used.

Across Java/Rust, typed OpenAPI differs in **111 documentation/title/summary values, one example and two vendor extensions**. Java YAML versus Rust JSON format is explicitly recorded. Two function-get outputs also differ by presence of `deploymentObjects.containerRuntimeAdapter`, and three UUID fields differ. Exact left/right values are retained, including absent versus null. These strict mismatches are not all established normative platform defects.

The prospective missing-input gap is closed: equal file hashes bind the exact raw requests before launch. Original temporary argv paths remain visible as strict argv differences; only verified file content is used for the separate content-bound argument comparison. Historical missing file bytes remain unavailable and historical comparisons stay unchanged.

## Isolation, cleanup and diagnostic attempts

Each launch required free fixed ports and absence of the shared CLI function-name prefix. Heap containers were isolated under their `soak-…` Compose project. CLI function ports were Docker-assigned loopback ports; no overlap with pre-existing heap bindings/container IDs was observed. Protected heap containers and registry remained present at every run checkpoint. No registry/Compose project was created by these CLI runs, and no global cleanup was performed.

`cli-cleanup-final.json` independently confirms absence of **25 recorded function-container IDs and seven owned-server observations**, including the initial aborted attempt. Neither 18080 nor 18081 has a listener. This narrow cleanup result is not an exhaustive historical resource inventory.

The first attempt exposed a recorder bug: the legitimate function-update fixture is YAML. That attempt and its cleanup were preserved; a focused RED was added and the helper now accepts only that exact numeric YAML fixture. The existing wrapper was not changed again. One later strict non-reuse port probe failed on closed TCP `TIME_WAIT`; the original failure remains recorded. The follow-up check showed no listener and successful reusable-server binding; final independent absence passed.

## Secret review and validation

Retained inputs are restricted to reviewed exact numeric config/patch or word-stats manifests. Credential/env/unknown fields and duplicate-key concealment are rejected before retention. The YAML exception is exact bytes, not a general permissive YAML parser. All actual retained inputs were revalidated. Fixture outputs/OpenAPI were reviewed and checked for private-key/long bearer-token patterns; no such credentials were detected. This is not a generic secret detector for arbitrary future CLI arguments or outputs.

**32 focused tests passed with `--no-cov`; Ruff passed.** RED logs cover missing pre-launch capture, duplicate-key concealment and the observed YAML fixture. No heavy/full suite was run. All artifact files are below 1 MiB. No production-source modifications, NanoFaaS changes, paid resources or remote writes were made by this work.

[Machine-readable results](cli-results.json) contain comparison/cleanup/identity references and code hashes. [Implementation and replay notes](cli-followup.md) describe the opt-in recorder; `cli-*-sequencer.py.gz` files preserve exact local replay programs. No further CLI runtime is active; heap scheduling is released.
