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

## Building on NanoLab

A package that uses NanoLab as an engine imports only `nanolab.api`, and
`nanolab.api.presentation` for the console and terminal views. The first does
not load the terminal interface.

```python
from nanolab.api import PlatformRequest, add_platform, resource_of
```

`packages/nanolab/tests/fixtures/api-signatures.json` records every name and
signature. Removing or changing one is incompatible and needs a new minor
version; adding one does not. Any other `nanolab` module can change without
notice.

## Access

| Access | How to select it | What NanoLab owns |
| --- | --- | --- |
| Source | `NANOFAAS_ROOT` on the pinned checkout | The build, the server and the functions |
| Distribution | `--distribution`, with a `--profile-root` export instead of a checkout | The server it starts from verified files, and the functions |

A distribution applies to the **local container CLI scenario** and to release
profile verification. It is not a generic option for every workflow.

A CLI scenario starts the server it judges and refuses `--control-plane-url`:
nothing identifies the version, language or modules of a server started
elsewhere, so a verdict on it would prove little. On Kubernetes it runs on a VM,
or on a local cluster with a recipe such as `cli-contract-k8s-native-parity.yaml`.

See the [distribution instructions](../README.md#use-an-existing-platform-distribution).
An `external` SSH host provider and a function's `EXTERNAL` execution mode are
separate inputs.
