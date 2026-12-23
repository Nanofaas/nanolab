# Shared rules and their consumers

| Rule | Before | Candidate implementation | Consumers and evidence |
| --- | --- | --- | --- |
| Prepare images and register owned functions | Already shared; no demonstrated duplicate | Existing `tasks/platform.py:add_platform`, `_add_build_tasks`, `_function_resource` | `build_validate_workflow`, `build_loadtest_workflow`; existing platform tests and ordered pilots |
| Verify recipe identity before acquiring functions | Metadata and running-image task construction repeated in validation and loadtest | `tasks/platform.py:add_recipe_identity_checks` emits the original separate tasks | Both workflow builders; `test_identity_plan.py` pins endpoint, distribution, cwd, dependencies and ordering, with a wrong-endpoint negative case |
| Interpret Rust build metadata | A shared rule incorrectly restricted release metadata to two provider modules | Existing `tasks/recipes/validation.py:verify_server_metadata`, provider condition removed | Recipe metadata checks for all providers; existing negative metadata contracts plus container/Rust regression |
| Release successfully acquired samplers in reverse order | Separate loops/brackets; partial starts and cleanup failures could strand samplers or hide load failures | `tasks/loadtest/sampling.py:SamplingGroup`, `_cleanup`, `sample_during` | ConcurrencyWatcherGroup, ResourceWatcherGroup, RunK6Task; partial startup, timeout, cancellation, repeated stop and nested cleanup failures in `test_sampling_lifecycle.py` |
| Compensate interrupted worker launch | Three concrete watchers assigned a thread before an exception-unsafe start | `tasks/loadtest/sampling.py:start_sampling_thread` transfers ownership only after launch succeeds | ConcurrencyWatcher, ResourceWatcher, ReplicaWatcher; real-thread interruption before/after launch and before identity publication, immediate restart and cleanup-failure tests |
| Display titles without changing step identity | Preview strings and presentation ordinals could determine the wrong row | `tui/presentation.py:step_title`; aggregator seeds `TaskDefinition.id` | Preview, dashboard, nested/dynamic/release steps and logs; repeated/renamed/reordered titles and finalization in `test_tui_identity.py` |

`add_platform` was already the correct common layer. Merely seeing similar
function preparation in two plans did not justify extracting another layer.
`RunK6Task` already has real consumers in ordinary loadtest, offload loadtest,
module-cost, offload-experiment and experiment 02. Their scientific policies
remain local. `loadtest_composite` remains the existing ordered Steps sequence;
there is only one construction consumer, so no additional generalization is
claimed for it.

Identity checks remain individually selectable, observable and journalled.
The constructor is deliberately not a replacement workflow engine. Compiled
container deployment/autoscaling plan text was compared with the baseline;
resource dependencies and task arguments have characterization tests.

Sonata owns deployment, registration and other workflow resource lifetimes.
Sampler adapters also support existing direct Python calls outside an engine
step scope. The narrow start/stop helper compensates their local acquisition
before propagating failure to Sonata. It does not schedule steps or own
platform resources. A sampler that raises during its own `start()` remains
responsible for compensating its partial internal acquisition. All three
concrete threaded samplers now implement that contract through the shared
launch helper, after a review reproduced a live-thread leak in the first
candidate. A later review reproduced interruption before native thread identity
publication. The per-launch admission gate now prevents a cancelled worker from
accessing sampler resources, including after immediate restart. Published workers
are joined; an unpublished native worker may remain dormant until scheduled,
then exits without target access. No bounded bootstrap lifetime is claimed.

The earlier helper checkpoint covered 64/64 statements and 18/18 branches; those
are historical denominators, before the protocol move and admission gate. Final
v3 full-package and changed-scope coverage are reported separately in `report.md`.
The relocated Sampling protocol remains re-exported from autoscaling for
compatibility, avoiding a new static import cycle.

Live TUI rows receive the actual selected plan through the runner's optional
`on_plan` callback. This preserves future/skipped-step visibility without
assuming an independently compiled preview has the same generated resource IDs.
The callback does not own resources or change task selection/execution.

Common input loading, dispatch import and ordinary run-directory selection now
work with experiment execution imports actively rejected in a clean Python
process (`test_common_import_boundary.py`). Experiment-only imports remain in
their branches; declarative configuration models remain in the common schema.
CLI/TUI/Python already share the runner operations documented in
[`docs/python-api.md`](../../python-api.md); no facade or second runner was added.
