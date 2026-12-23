# Independent TUI presentation audit — 2026-12-23

The candidate passes the exercised title routing, identity, composite execution,
cleanup lifecycle and ordinary narrow-terminal checks. It is **not presentation
clean**: the sidecar leaves six failing cases covering two production defects.
No production code was changed by this sidecar.

## Scope and reproducibility

Only these files were added:

- `packages/nanolab/tests/test_tui_presentation.py`
- `docs/testing/evolution-20261223/tui-presentation-audit.md`

Read repository `CLAUDE.md` and `packages/nanolab/CONVENTIONS.md`; no `AGENTS.md`
was found under the repository. This audit examines the current uncommitted
candidate, independently of other audit reports. It reads the saved baseline
plan evidence, not the external product checkout. There was no network,
provisioning, product-source contract check, push, or baseline regeneration.
Real engine runs use only in-memory callbacks and resources.

Baseline input: `docs/testing/evolution-20261223/baseline-plans.jsonl`.
SHA-256: `b2756d1cd4ac6de77f082ea51d56d9f682126b9bd65c2406660eb503ec330ad4`.
The baseline fixture fails if the evidence is missing or malformed; it does not
silently skip. The snapshot is dated evidence, not a fresh candidate plan compile.

Final focused command:

```bash
env -u NANOFAAS_ROOT .venv/bin/pytest --no-cov \
  -c packages/nanolab/pyproject.toml \
  packages/nanolab/tests/test_tui_presentation.py \
  packages/nanolab/tests/test_tui_identity.py \
  packages/nanolab/tests/test_tui_workflow.py \
  packages/nanolab/tests/test_tui_workflow_controller.py \
  -q --tb=short -p no:cacheprovider
```

Result: **63 passed, 6 failed in 0.82s**, exit 1. The new sidecar contributes
27 passes and six failures; the 36 neighboring cases pass. Failures are ordinary
assertions/errors, not xfails. The earlier sidecar-only run, before adding the
real composite-failure case, was 26 passed and six failed.

```bash
.venv/bin/ruff check --no-cache packages/nanolab/tests/test_tui_presentation.py
.venv/bin/ruff format --no-cache --check packages/nanolab/tests/test_tui_presentation.py
```

Both pass after applying the two Ruff automatic fixes and formatting the file.
No full package quality or external-source suite was run by this sidecar.

## Behavioral evidence

| Path | Test evidence | Outcome |
| --- | --- | --- |
| Preview | Actual `NanofaasTUI._render_plan`, real compiled in-memory workflows, non-TTY console | Ordinals/periods hidden, literal bracketed titles preserved |
| Dashboard, nested rows, logs | Eleven independently specified raw/display pairs, including legacy names, acronyms, version punctuation and Rich-looking titles | Same displayed wording; raw titles and task IDs unchanged |
| Composite and cleanup | Real `Steps` execution with a resource acquire/release and repeated displayed child titles | Distinct child IDs; release callback runs; cleanup row and log agree |
| Dynamic work | Synthetic runtime-only top-level event after real execution, and a synthetic child/grandchild tree | Does not consume identified preview rows; descendants finalize |
| Reordered repeated titles | Reversed terminal events with changed event titles, for passed/failed/skipped | Planned row order/labels and IDs retained; correct terminal status |
| Finish | Real composite exception plus unexecuted planned task; synthetic interrupted descendants; repeated finish | Cleanup succeeds, unexecuted preview row skips, interrupted descendants cancel, terminal timestamps present, no pending/running glyphs |
| Narrow terminals | Widths 20, 40, 80, 120, logs visible/hidden; Rich cell-width checks | No crashes, overflow, leaked formatting tags or escape backslashes for ordinary details |
| Literal title markup | `[red]x[/red]` and unmatched closing tags in task titles | Preserved as literal text, including nested rendering |
| Literal detail markup | Failed parent/child events with unmatched or valid Rich tags | FAIL: renderer crash or lost literal text |

Narrow rendering checks establish bounded output and absence of crashes for the
covered cases, not legibility of every label at width 20. Wide render assertions
separately check actual wording, avoiding false failures from wrapping/truncation.
The malformed-detail test reaches the actual full dashboard renderer at width 20
and crashes there; subsequent widths in that case are not reached. Valid-tag
details render at 20/40/120 but fail the literal row-text assertion.

## Compiled baseline title audit

The JSONL contains 307 records: 228 PASS and 79 BLOCKED. The successful records
contain 5,365 task rows and 618 distinct raw titles: 3,231 consumer rows,
1,067 acquire rows and 1,067 release rows. There are 374 `Steps` wrapper rows;
their runtime child titles are not serialized into this evidence.

The audit applies the candidate `step_title` to every recorded task title.
It checks an imperative first word plus a nonempty object, uppercase initial,
no unexplained capitalized interior token, no trailing period and no leading
numeric ordinal. This is a deterministic lexical regression check, **not an
English grammar or semantic correctness proof**. The verb allowlist is fixed
in the test and reviewed independently of formatter output. Only these interior
capitalizations are allowed: `API B6 CLI Compose Docker HTTP Helm IDs Kubernetes
Minikube VM`. They are technology names, acronyms, the plural acronym IDs, and
the named B6 protocol. Ordinary action words such as Build, Stage and Publish
are deliberately not allowlisted. New proper names require explicit review.

| Rule on displayed baseline titles | Result |
| --- | --- |
| Imperative verb and object | PASS for all 5,365 rows under the reviewed lexical rule |
| Sentence case | FAIL: 54 rows, 36 distinct titles, across 23 plans; all are cleanup rows |
| No final period | PASS; raw baseline already contains no final periods |
| Hidden ordinal prefix | PASS; raw baseline titles already contain no ordinal prefixes |

Ordinal-bearing **IDs remain untouched**. Synthetic ordinal-bearing titles in
the behavioral tests provide the non-vacuous ordinal-hiding evidence. Likewise,
explicit period-bearing titles exercise removal that the baseline cannot test.

The formatter changes 28 baseline rows across seven raw title forms:
`Control-plane info` (6), `Control-plane contract` (6), `Replicas of word-stats-java`
(6), `Runtime config snapshot` (5), `Owned contract capture network` (2),
`Preflight selected host Minikube` (2), and `Independent one-shot service
calibration` (1). These display rewrites satisfy the lexical imperative rule;
the corresponding `Release ...` wrappers still expose ordinary capitalized
words and are not covered by the whole-title legacy mapping.

## Specific fixes needed

1. **Render event detail literally.** In
   `packages/nanolab/src/nanolab/tui/workflow.py`, `_format_step_label` escapes
   the title but interpolates `step.detail` directly into Rich markup.
   Escape the detail or construct a styled `Text` value. `[/unmatched]` currently
   raises `rich.errors.MarkupError` in both top-level and nested rows;
   `[red]failure[/red]` silently becomes `failure`. Preserve the original detail
   in snapshots/logs. Four failing `test_failed_event_details_are_literal_text`
   parameter cases reproduce this without external execution.
2. **Normalize cleanup display sentence case.**
   `tasks/resource_tasks.py::resource_of` can generate `Release Build frozen
   artifacts`; `tui/presentation.py::step_title` currently leaves it unchanged.
   Normalize ordinary action-word capitalization in the presentation policy
   while retaining proper names/acronyms and raw task identity. More idiomatic
   cleanup wording may also be appropriate, but blanket lowercasing would
   damage Docker, Helm, API and VM. The baseline sentence-case failure and
   `test_cleanup_generated_from_action_title_uses_sentence_case` expose this
   both in saved real plan titles and a newly compiled real preview.

No production fix is included because it is outside the authorized write scope.

## Limits and uncovered runtime paths

- The 79 blocked records have no compiled titles to audit. Reasons include
  missing containerd Maven configuration (25), experiment-01 requiring compare
  and a prepared distribution (25), idle-reactivation role requirements (10),
  HPA scale-to-zero configuration (5), missing profile-set input (4), offload
  role separation (3), missing profile input (2), and five singleton blockers:
  recipe CLI endpoint/role, Azure Spot module-cost machines, missing distribution,
  telemetry-overhead qualification, and wrong workflow kind for load-test.
- The synthetic runtime-only events prove renderer/aggregator behavior, not all
  production dynamic task titles. No live k6, sampling, remote resource cleanup,
  provider failure, asynchronous cancellation, journal resume or terminal input
  thread was exercised by this new file.
- Actual production expansion remains unaudited: validation async lifecycle
  children in `tasks/validation/workflow.py`; native Kubernetes lifecycle
  commands in `tasks/validation/native_kubernetes.py`; runtime-built workflows
  in `tasks/idle_reactivation_runtime.py`, `tasks/soak/runtime.py`, and
  `tasks/heap_analysis/runtime.py`. Static inspection finds a potential lexical
  gap, `Native API {method} {path}`, which is not an imperative title; its actual
  event visibility was not established and it is not counted as a reproduced
  presentation failure.
- A real composite failure does not emit a row for its never-started child;
  the test checks all recorded phases and the unexecuted **top-level** preview
  row. It does not claim that every hypothetical child is displayed as skipped.
- This sidecar does not test child events arriving before an unknown dynamic
  parent, late events arriving after finish, all empty-plan end states, arbitrary
  control characters, or every Unicode wrapping case. Neighboring identity tests
  cover a child arriving before the start of an already identified parent.

## Exact sentence-case violations in the saved baseline

Counts are task-row occurrences, not unique workflows.

| Displayed cleanup title | Rows |
| --- | ---: |
| `Release Archive digest-pinned one-shot runtime images` | 1 |
| `Release Assemble staged recipe` | 3 |
| `Release Bootstrap cloud container VM` | 1 |
| `Release Bootstrap edge-0 container VM` | 1 |
| `Release Bootstrap edge-1 container VM` | 1 |
| `Release Build frozen contract artifacts` | 2 |
| `Release Check recipe soak daemon support` | 2 |
| `Release Clear interrupted managed containers` | 5 |
| `Release Fetch recipe evidence from stack VM` | 2 |
| `Release Forward recipe API from Minikube to host loopback` | 2 |
| `Release Install the workbench collection` | 1 |
| `Release Load recipe images into selected Minikube` | 2 |
| `Release Own recipe namespace nanofaas-recipe-5bca5e9a9166` | 1 |
| `Release Own recipe namespace nanofaas-recipe-5e8294e09344` | 1 |
| `Release Own recipe namespace nanofaas-recipe-a822aee43666` | 1 |
| `Release Own recipe namespace nanofaas-recipe-f0812866b67d` | 1 |
| `Release Owned contract capture network` | 2 |
| `Release Pin function registrations to immutable target image IDs` | 1 |
| `Release Preflight selected host Minikube` | 2 |
| `Release Prepare multiarch recipe builder` | 1 |
| `Release Publish recipe loadtest-container-jvm.yaml` | 1 |
| `Release Publish recipe validate-container-bash.yaml` | 1 |
| `Release Publish recipe validate-container-jvm-service-native.yaml` | 1 |
| `Release Publish recipe validate-container-jvm.yaml` | 1 |
| `Release Publish recipe validate-container-multiarch-jvm.yaml for both platforms` | 1 |
| `Release Publish recipe validate-container-native-service-jvm.yaml` | 1 |
| `Release Publish recipe validate-container-native.yaml` | 1 |
| `Release Publish recipe validate-container-services-jvm.yaml` | 1 |
| `Release Publish recipe validate-container-watchdog.yaml` | 1 |
| `Release Publish staged recipe in stack VM` | 2 |
| `Release Stage contract catalog` | 2 |
| `Release Stage recipe in stack VM` | 2 |
| `Release Stage recipe one-shot-jvm.yaml` | 1 |
| `Release Stage recipe validate-k8s-jvm.yaml` | 2 |
| `Release Stage recipe validate-k8s-native.yaml` | 2 |
| `Release Verify recipe watchdog artifact` | 1 |

## Integrated correction

After preserving `tui-presentation-red.log`, the coordinator corrected both
production defects centrally. Dashboard details now use literal escaping.
Release titles lower only the reviewed ordinary acquisition action word;
proper names, acronyms, snapshots and identity remain unchanged. The full
NanoLab `test_tui*.py` selection passes: **171 passed in 1.55 seconds**, recorded
in `tui-candidate-complete.log`. This supersedes the earlier red candidate
verdict for these two defects, not the explicitly listed coverage limits.

## Follow-up spot check

The reviewer confirmed the integrated fixes with nine targeted tests and narrow
render probes. One pre-existing literal-detail limit remains: Rich converts
`error :warning: token` to `error ⚠ token`. Bracket escaping does not disable
emoji substitution. This is recorded for the next authorized implementation
step; the pending platform decision stops further changes for now.

## Authorized continuation: literal details completed

After the user authorized continued NanoLab work, the emoji case was added to
both parent and nested error-detail tests. It failed before implementation
(`tui-literal-emoji-red.log`). Rows now return styled literal Rich Text rather
than interpolating event text into markup. All 173 NanoLab TUI cases pass
(`tui-literal-candidate.log`), including literal brackets, emoji-like text,
repeated titles, finalization and narrow terminals. This resolves the follow-up
literal-detail defect; dynamic inventory limits remain as documented.
