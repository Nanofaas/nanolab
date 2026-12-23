# Python operations

Use the installed `nanolab` package. CLI `run`, TUI execution and comparison
cells already delegate validation and execution to `nanolab.runner`; a Python
caller should use those operations rather than reproduce provisioning or cleanup.
Preset names resolve from bundled assets and operator files through
`nanolab.application.inputs`. Outputs belong to the operator workspace.

The small orchestration surface is:

| Operation | Purpose |
| --- | --- |
| `application.inputs.load_scenario`, `load_environment` | Resolve inputs and validate their public configuration; `None` environment means local |
| `plans.dispatch.build_scenario_workflow(..., dry_run=True)` | Construct a side-effect-free plan for compilation; does not execute it |
| `runner.check_run` | Apply the same option and environment checks as the entry points; raises `RunInputError` |
| `runner.run_directory` | Select the normal output location and reject occupied evidence directories where required |
| `runner.run_and_record` | Execute with the existing ownership, cleanup, verdict and metadata behavior; propagate failure |

`ToolPaths` separates source/profile metadata, distributed assets and writable
outputs. Use `default_tool_paths()` for the normal environment defaults, or
`ToolPaths.from_roots(..., workspace_root=...)` for explicit roots. Sonata's
compiled tasks, selection and event contracts remain unchanged.

For a local source recipe, set `NANOFAAS_ROOT` to the pinned platform checkout
and the matching functions/SDK roots **for this process**. This differs from
source-contract tests, which use the Java checkout. Then inspect a plan:

```python
from nanolab.application.inputs import load_environment, load_scenario
from nanolab.plans.dispatch import build_scenario_workflow
from nanolab.runner import check_run
from nanolab.workspace.paths import default_tool_paths

paths = default_tool_paths()
scenario_path = paths.scenarios_dir / "deployment-lifecycle-container.yaml"
scenario = load_scenario(scenario_path)
environment = load_environment(None)
check_run(
    scenario,
    environment,
    scenario_path=scenario_path,
    environment_path=None,
)
preview = build_scenario_workflow(
    scenario,
    environment,
    paths=paths,
    run_dir=paths.runs_dir / "preview",
    dry_run=True,
    scenario_path=scenario_path,
)
for step in preview.compile().tasks:
    print(step.task_id, step.task.title)
```

To execute that authorized workload, use the same validated inputs. This block
starts local resources and invokes the recipe build; it is not planning:

```python
from nanolab.cli.progress import ConsoleProgressSink
from nanolab.runner import run_and_record, run_directory

run_and_record(
    sink=ConsoleProgressSink(write=print),
    scenario_config=scenario,
    environment_config=environment,
    scenario_path=scenario_path,
    environment_path=None,
    paths=paths,
    keep=False,
    run_dir=run_directory(scenario, None, paths),
)
```

The sink is presentation only; a compatible Sonata event sink can replace it.
An optional `on_plan` callback on `run_and_record` receives the actual selected
Sonata `TaskDefinition` records before execution. Use those identities when
prepopulating live progress; independently compiled previews can have different
resource IDs. The callback does not replace execution or own its resources.
Retain `run-metadata.json`, journals and workflow artifacts for outcomes rather
than deriving success from printed titles. TUI titles hide ordinal prefixes;
compiled IDs and raw titles retain their event/filter/journal identity.

## Access limits

Source recipes delegate to official pinned platform builds. The existing
prebuilt distribution path is supported by the **local container CLI scenario**
and by release profile verification; it is not a generic option for every
workflow. A trusted `--profile-root` export can replace the product checkout.
See the [distribution instructions](../README.md#use-an-existing-platform-distribution).
Do not treat an unsupported combination as a new E2E row.

An existing HTTP endpoint, an `external` SSH host provider and a function's
`EXTERNAL` execution mode are separate inputs. The existing non-recipe local
Kubernetes CLI endpoint branch still needs its client/catalogue inputs; the
current evolution evidence does not establish source-free external execution.
The [evolution ledger](testing/evolution-20261223/progress.md) records remaining
access and parity obligations. Do not interpret this API example as completion
of those obligations.
