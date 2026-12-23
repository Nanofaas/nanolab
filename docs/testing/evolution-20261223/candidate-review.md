# Independent candidate review against `07cf32ad`

Reviewed the uncommitted NanoLab candidate on 2026-12-23. **One reproduced
resource-cleanup regression and one preview/execution identity integration gap
remain.** The literal Rich `Text` and metadata fingerprint corrections pass
the inspected checks. These findings are independent of issue 156's metrics gap;
this review does not establish parity or completion of the broader goal.

Only this report was added. No production, test, other evidence, or NanoFaaS
files were edited. No network, provider execution, Docker, k6, external-product
source check, push, or full quality suite was performed.

## Findings

### P2 — Interrupted sampler startup can leave a live watcher unowned

**Changed location:**
`packages/nanolab/src/nanolab/tasks/loadtest/sampling.py:55`–58.
Caller: `tasks/loadtest/concurrency.py:475`–480.
Concrete acquisition: `tasks/loadtest/concurrency.py:545`–548.

`SamplingGroup.start()` records ownership only after `sampler.start()` returns.
Its new contract says that a failing sampler must compensate its own partial
startup. The existing `ConcurrencyWatcher.start()` does not implement that
contract: it stores its thread and calls `Thread.start()` without an exception
handler. An interruption after the worker launches but before startup returns
therefore leaves a live sampler outside `_owned`. The exception path and even a
subsequent explicit `group.stop()` cannot stop it. The daemon can continue polling
while the workflow unwinds resources, and that watcher cannot be restarted
because its `_thread` remains set.

This is a demonstrated regression from `07cf32ad`, whose concurrency group calls
`self.stop()` across its watchers on startup failure, including the failing one.
The probe used the actual candidate `ConcurrencyWatcher`, a constant in-memory
probe, and a real idle worker thread. A temporary monkeypatch called the real
`Thread.start()` and then raised `KeyboardInterrupt`, modeling cancellation
between launch and return. The baseline group class was extracted from
`git show 07cf32ad:packages/nanolab/src/nanolab/tasks/loadtest/concurrency.py`.
Both groups received the same watcher implementation and injected failure:

```text
baseline real_thread_alive_after_group_stop= False
candidate real_thread_alive_after_group_stop= True
```

The review probe explicitly stopped the remaining watcher in `finally` and
verified all probe threads had terminated. There was no HTTP or other external
I/O. This is fault injection, not a claim that a real benchmark cancellation was
observed.

**Needed correction:** make concrete sampler startup exception-safe for a
partially launched worker, or retain an explicit compensation mechanism for
the sampler whose startup failed. Preserve the primary cancellation/error and
still unwind earlier owners. Simply promising atomic startup at the group layer
does not make the existing implementations atomic.

**Test gap:** `test_sampling_lifecycle.py` thoroughly exercises reverse cleanup,
secondary errors, evidence writing, and repeated stop. Its failing-start fake
does not acquire anything before raising, and the assertions explicitly exclude
stopping that fake. Add coverage with an actual watcher and interruption after
worker launch; the current tests cannot detect this leak.

### P2 — Identified preview rows can belong to a different execution plan

**Changed location:** `packages/nanolab/src/nanolab/tui/app.py:530`–539.
Supporting locations: `tui/event_aggregator.py:53`–63 and 186–195;
`plans/heap_analysis.py:49`–57; `plans/soak.py:91` and 122–129.

The TUI now seeds `TaskDefinition` IDs from `preview.compile()`, but its action
calls the runner, which independently builds the actual execution workflow.
There is no shared identity context between those builds. Heap-analysis and soak
generate a fresh UUID-based builder name during plan construction, and that name
is embedded in the compiled acquire/release task IDs. Thus those real events
cannot finish their preview rows. Because every preview row already has an ID,
the aggregator appends the unmatched execution rows as dynamic work; `finish()`
then labels the stale preview rows as skipped.

**Reproduction:** load the distributed
`memory-heap-analysis-control-plane-container.yaml`, construct and compile
`build_heap_analysis_plan` twice with identical arguments, an executor that
rejects execution, and `/unused` source/run paths. No workflow was executed and
no external source was read. The five compiled task IDs differed at positions
002 and 004 because the builder UUID changed. Seed an aggregator with the first
plan's `TaskDefinition`s, feed `task.passed` events from the second plan, and
finish it. The resulting seven rows were:

| Row | State |
| --- | --- |
| 001 acquire local registry | success |
| 002 acquire preview UUID builder | skipped |
| 003 capture/analyze heap dumps | success |
| 004 release preview UUID builder | skipped |
| 005 release local registry | success |
| 002 acquire execution UUID builder | success |
| 004 release execution UUID builder | success |

This misrepresents which planned resources actually ran and appends their
execution rows outside plan order. The UUID generation predates this patch, and
the old string-only matching also mishandled changed preview titles; this is
**not** a claim that the baseline correctly handled these workflows. It is an
unresolved integration requirement of the new ID-seeded approach, with a
concrete stale/duplicate-row symptom in the candidate.

**Needed correction:** seed live rows from the actual execution plan or carry a
shared per-run identity context from preview into execution. Do not recover by
matching display titles: that would undo the repeated-title identity guarantee.
Any reuse must retain dry-run/runtime resource semantics and unique ownership.

**Test gap:** `test_tui_identity.py` supplies matching synthetic IDs, and the
updated application tests use fixed fake compiled tasks. The presentation
sidecar's real engine tests compile and run the same workflow object. None
tests the actual two-build preview-to-run boundary with fresh builder names.

## Other production changes reviewed

All 16 modified tracked production files in `git diff 07cf32ad --
packages/nanolab/src` were inspected, plus both untracked production additions.
The following checks did not expose another concrete regression:

| Area and files | Review result and limits |
| --- | --- |
| `tasks/loadtest/{__init__,concurrency,resources,sampling}.py` | Successful ownership unwinds in reverse order. Stop failures do not prevent remaining cleanup/evidence writing, and primary load failures retain secondary notes. Partial startup remains the finding above. No actual metrics sampling benchmark was run. |
| `tasks/platform.py`, `tasks/validation/workflow.py`, `tasks/loadtest/__init__.py` | Shared recipe identity helper retains individual metadata/image steps, resource dependencies, execution role, endpoint, container cwd fallback, and Kubernetes target dependency. Tests verify placement before first function acquisition. Unsupported-container checks remain. No real platform provisioning was performed. |
| `tasks/recipes/validation.py:269`–296 | Rust release-profile interpretation now applies to container as well as Kubernetes/containerd. The JVM/native/Rust × three-provider metadata matrix checks mismatches and unsupported Rust profile rejection. This is local contract coverage, not verification of external runtime metadata. |
| `tasks/recipes/validation.py:349`–357 | String endpoints retain the original fingerprint payload. Deferred endpoints now use a JSON-compatible resource-title identity, matching the existing HTTP adapter convention; compilation of the Kubernetes recipe plan succeeds. Tests do not establish end-to-end journal resume compatibility or disambiguate distinct resources sharing one title. No new collision regression was established. |
| `tui/workflow.py:134`–142, `tui/presentation.py`, `tui/app.py:622` | Only the trusted status icon is parsed as markup; title and detail are appended literally to `Text`, and preview also uses `Text`. Parent/child probes with bracket tags, unmatched closing tags, backslashes and `:warning:` preserve literal text at widths 20/40/120. The previously reported emoji substitution is fixed. Reviewed cleanup verbs normalize without lowercasing Docker/Helm/API/VM. |
| `tui/event_aggregator.py`, `tui/models.py`, `tui/workflow_controller.py` | Matching IDs handle repeated/renamed/reordered titles and skipped events; terminal timestamps and recursive finish close pending/running rows. Final refresh and terminal cleanup preserve primary failures in the tested paths. The two-build identity gap remains; late events after finish and unknown dynamic-parent ordering are not established by this review. |
| `application/inputs.py`, `plans/dispatch.py`, `runner/__init__.py`, `runner/soak.py` | Moved imports remain in the corresponding soak/one-shot/sealed-run branches. `Status` is annotation-only and its runtime `cast` uses a string. Isolated-process negative import guards pass for ordinary scenario loading, dispatch import, and loadtest run-directory selection. These guards do not compile/execute every common plan or prove complete transitive isolation. |
| `devtools/quality.py` | The new module entry point invokes the existing quality runner. A mocked subprocess test checks all commands run and failures propagate. The expensive actual quality commands were not run here. |

The six new `scripts/evolution-*.py` support tools were also read: inventory,
metrics, plan timings, plan capture, curl recording, and traceability. Their
relevant inventory/traceability tests were inspected, not rerun. None of the
measurement, plan-capture, or HTTP-recording scripts was executed. Their reports
and static inventory checks are not runtime parity evidence. This review does
not resolve their documented coverage/measurement limitations or issue 156.

## Validation performed

```bash
env -u NANOFAAS_ROOT PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest --no-cov \
  -c packages/nanolab/pyproject.toml -q -p no:cacheprovider \
  packages/nanolab/tests/tasks/loadtest/test_sampling_lifecycle.py \
  packages/nanolab/tests/tasks/recipes/test_identity_plan.py \
  packages/nanolab/tests/tasks/recipes/test_validation.py \
  packages/nanolab/tests/test_tui_identity.py \
  packages/nanolab/tests/test_tui_presentation.py \
  packages/nanolab/tests/test_tui_workflow_controller.py \
  packages/nanolab/tests/test_common_import_boundary.py \
  packages/nanolab/tests/test_quality.py \
  packages/nanolab/tests/test_soak_cli.py
```

**173 passed, 1 skipped in 1.77s.** The skip is the explicitly marked NanoFaaS
source contract in `test_soak_cli.py`; no source checkout was supplied. Additional
lightweight in-memory probes reproduced the two findings and verified literal
Rich rendering. Probe code was run from stdin; no test files were added or
modified. Passing tests do not negate the uncovered findings.

Review conclusions apply to the working-tree code inspected here, not a committed
release or an immutable candidate build. Metrics parity, remote-provider behavior,
full journal/resume execution, and the broader goal remain outside this result.

## Authorized TUI identity correction — 2026-12-23

The preview/execution identity finding above is preserved as historical review
evidence. The subsequent authorized correction changes only the live-run call
in `packages/nanolab/src/nanolab/tui/app.py`: it passes `planned_steps=None`
instead of IDs from the independently built preview. The existing aggregator
then creates rows from actual runtime events and matches subsequent events by
their task IDs. No title matching, plan reuse, public signature change, or
controller/aggregator change was introduced. Static preview rendering still
uses the compiled preview. This correction did not edit sampler files.

Inspection of installed Sonata 0.7.1 established that `WorkflowEvent` and the
engine reporting path expose task lifecycle/log events, not a runtime compiled
plan event. `WorkflowObserver` provides completion hooks only. Consequently,
the minimal TUI-only correction displays observed runtime tasks; it cannot
prepopulate future tasks that never emit events. The controller's existing
`planned_steps` interface remains available to callers that have a matching
execution plan, including legacy string-only callers.

**Tests first:** added
`test_live_dashboard_uses_execution_ids_after_two_heap_plan_builds` in
`packages/nanolab/tests/test_tui_app.py`. It builds the actual distributed
heap-analysis plan twice, confirms distinct UUID-based acquisition/release IDs,
and replays the second compiled plan's started/passed events through the real
application live-run entry point, controller, sink and aggregator. External
execution and terminal input are replaced at their boundaries; no heap-analysis
or Docker task bodies execute. Final assertions require exactly the five runtime
rows, in runtime order, all successful and timestamped, without stale preview IDs.

- Before the production correction: **1 failed in 0.46s**, with two extra rows
  and mismatched builder IDs, reproducing the reviewed defect.
- After the correction: **1 passed in 0.42s**.
- Four existing application assertions were updated to require event-populated
  live rows instead of assuming independently built preview IDs are reusable.
- Full TUI suite: **174 passed in 1.52s** (the prior 173 plus this regression).
- Package types: **0 errors, 0 warnings, 0 notes**.
- Ruff check passed for both changed Python files; Ruff formatting was applied.

Validation commands:

```bash
env -u NANOFAAS_ROOT PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest --no-cov \
  -c packages/nanolab/pyproject.toml -q -p no:cacheprovider \
  packages/nanolab/tests/test_tui_app.py::test_live_dashboard_uses_execution_ids_after_two_heap_plan_builds \
  --tb=short
env -u NANOFAAS_ROOT PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest --no-cov \
  -c packages/nanolab/pyproject.toml -q -p no:cacheprovider \
  packages/nanolab/tests/test_tui*.py
.venv/bin/basedpyright --project packages/nanolab
.venv/bin/ruff check --no-cache \
  packages/nanolab/src/nanolab/tui/app.py packages/nanolab/tests/test_tui_app.py
```

**Handoff via the coordinator to Mendel:** this correction is ready for the
exact-reviewed sidecar/hash update. The changed production surface is
`tui/app.py`; supporting test evidence is in `test_tui_app.py`. This continuation
did not regenerate traceability snapshots or their reviewed hashes. The historical
sampler finding, issue 156, metrics parity and broader completion are not resolved
or re-evaluated by this TUI-only fix.

## Capability-preserving runtime plan callback and observed dynamic title

This authorized follow-up **supersedes the event-only approach above**. That
approach removed stale preview IDs but lost future/unexecuted live rows, which
does not meet the no-capability-loss requirement. The earlier red/green evidence
and review remain historical.

### Actual runtime plan publication

`runner.run_and_record` now accepts an optional keyword-only `on_plan` callback
and forwards it to `runner.execute_workflow`. Immediately before
`_run_selected_workflow`, the runner compiles the actual built workflow with the
same `Selection` that execution will use, then publishes an immutable tuple of
Sonata `TaskDefinition` records. Callers without a callback incur no additional
plan compilation. The previous lazy-import changes remain in place.

The TUI passes `TuiWorkflowSink.set_plan` through this callback. The sink adds
pending rows to the existing aggregator and refreshes the dashboard before any
selected task executes. Provisioning rows and logs remain intact. Static preview
still compiles separately; none of its potentially stale IDs is seeded into the
live dashboard. Existing public calls remain supported through optional defaults;
the controller's original `planned_steps` interface remains unchanged. No engine
modification, global hook, context variable, or title-based identity fallback was
introduced.

The failure test also exposed an existing controller behavior that marked the
next unexecuted row failed after the engine had already reported a failed task.
`_failure_targets` now avoids synthesizing another failure when no row is running
and a failed row already exists. Normal finalization marks unexecuted tasks
skipped, while keeping the actual failed task and successful cleanup intact.

### Runner-boundary red/green evidence

The former event-replay test was replaced by the two-case
`test_live_dashboard_seeds_actual_runner_plan_before_execution` in
`test_tui_app.py`. It exercises the real chain:

```text
TUI _execute_workflow -> _run_current_workflow -> runner.run_and_record
-> execute_workflow -> _build_run_workflow -> build_scenario_workflow
-> actual heap-analysis plan -> selected compilation -> on_plan -> TUI sink
```

The distributed JVM heap-analysis preset is built once for static preview and
again inside the actual runner. The test confirms the UUID-based acquire/release
IDs differ, all five actual runtime rows are pending before execution, and a
prior provisioning row/log survives. Provisioning, execution, terminal input,
and the execution-related heap verdict are replaced at their boundaries;
the existing test fixtures isolate host provenance/checks and output paths.
No NanoFaaS source or external infrastructure is used.

- Initial red: **2 failed**, because before execution the dashboard contained
  only the provisioning row, not the five pending runtime rows.
- After callback wiring: success passed; failure remained red because the next
  unexecuted task was incorrectly marked failed.
- After the controller correction: both pass. The failure case ends with one
  failed builder, two skipped/unexecuted rows and successful registry cleanup,
  with no waiting rows, no stale UUIDs, and terminal timestamps for every row.
- Two additional callback tests exercise a real in-memory Sonata workflow via
  `run_and_record`: only the selected consumer and its resources are published,
  publication precedes acquisition, and a raising callback unwinds provisioning
  without executing any task. Both were red before `on_plan` existed and green
  afterward. All four targeted cases passed in 0.55s.

### Narrow normalization of an observed dynamic branch

`baseline-heap-java-product-root.log:9` contains:

```text
[002.build-all-images-before-deploying-or-measuring/prerequisite-control-plane] running  prerequisite control-plane
```

This dynamic child title was absent from the compiled baseline inventory.
`tui.presentation.step_title` now maps only the demonstrated lowercase
`prerequisite ` prefix to `Prepare prerequisites for `, preserving the suffix.
For this event, the displayed title is `Prepare prerequisites for control-plane`.
No raw task ID, parent ID, stored title, or other title family was renamed.

Two tests were added first in `test_tui_presentation.py`: the shared
preview/dashboard/nested/log consistency case and an exact observed-child-ID
case. **2 failed in 0.42s** before the correction, then **2 passed in 0.38s**.
Both assert identity preservation; the existing shared case also checks formatter
idempotence. This narrow correction does not claim coverage of other dynamic
title families that may emerge.

### Final verification and handoff

- Full `packages/nanolab/tests/test_tui*.py`: **179 passed in 1.70s**.
- Before the two title cases were added, the full TUI suite plus
  `test_common_import_boundary.py` and `test_soak_cli.py` reported
  **220 passed, 1 skipped in 2.59s**.
- Related `test_scenario_resume.py`, `cli/test_command_surface.py`,
  `cli/test_comparison.py`, `workspace/test_staging.py`,
  `tasks/validation/test_distribution.py` and `one_shot/test_public_cli.py`:
  **92 passed, 47 skipped in 1.51s**, with `NANOFAAS_ROOT` unset.
- All pytest runs used `.venv/bin/pytest --no-cov`, package configuration,
  `PYTHONDONTWRITEBYTECODE=1` and `-p no:cacheprovider`.
- Final `.venv/bin/basedpyright --project packages/nanolab`:
  **0 errors, 0 warnings, 0 notes**.
- Ruff check and format-check passed for all eight changed Python files;
  `git diff --check` passed for the touched tracked files.

**Mendel handoff via the coordinator: ready for exact-reviewed sidecar/hash
updates.** Production surfaces changed in this follow-up:

- `packages/nanolab/src/nanolab/runner/__init__.py`
- `packages/nanolab/src/nanolab/tui/app.py`
- `packages/nanolab/src/nanolab/tui/event_aggregator.py`
- `packages/nanolab/src/nanolab/tui/workflow.py`
- `packages/nanolab/src/nanolab/tui/workflow_controller.py`
- `packages/nanolab/src/nanolab/tui/presentation.py`

Tests changed: `packages/nanolab/tests/test_tui_app.py` and
`packages/nanolab/tests/test_tui_presentation.py`. This report was appended;
traceability snapshots and exact-reviewed hashes were not regenerated here.
Sampler files and NanoFaaS were not modified by this continuation. No metrics
parity or broader goal-completion claim follows from these checks.

## Observed toolchain child title and production freeze

The subsequent evidence in `baseline-heap-java-product-root.log:13` names the
dynamic child `002.build-all-images-before-deploying-or-measuring/toolchain-control-plane`
with raw title `toolchain control-plane`. Only the demonstrated lowercase
`toolchain ` prefix is now normalized centrally to `Inspect toolchain for `.
The displayed title is `Inspect toolchain for control-plane`; raw task/parent
IDs and stored titles remain unchanged. The neighboring `build control-plane`
title needs no new rule because the existing initial capitalization already
produces the imperative `Build control-plane`.

Tests were added before the formatter change: the shared
preview/dashboard/nested/log consistency case and the exact observed dynamic
child identity case. Both were red (**2 failed in 0.39s**) and then green
(**2 passed in 0.39s**). The dynamic identity test is now parameterized for both
observed prerequisite and toolchain children.

Final verification after this narrow change:

- Full `test_tui*.py` selection: **181 passed in 1.67s**, using the same offline
  `--no-cov` command documented above.
- Package basedpyright: **0 errors, 0 warnings, 0 notes**.
- Ruff check and format-check pass for `tui/presentation.py` and
  `test_tui_presentation.py`.

The actual-plan callback remains complete and tested, with future/unexecuted
rows preserved. **Production changes owned by this continuation are now frozen**
for the coordinator's full pure/source/wheel checks. No experiment production,
sampler, or NanoFaaS files were changed here. The reported external-function
context failure and helper-test results are not reclassified or independently
reverified by this presentation change.

Mendel handoff: include the latest `tui/presentation.py` and
`test_tui_presentation.py` changes in the exact-reviewed hash refresh, alongside
the previously listed callback surfaces. This report is appended evidence;
the traceability artifacts themselves remain untouched by this continuation.
