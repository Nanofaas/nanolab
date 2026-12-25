from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from rich.console import Console
from rich.table import Table
from sonata_engine import Selection, TaskDefinition
from sonata_engine.workflow.context import active_sink, bind_workflow_sink
from sonata_engine.workflow.event_builders import build_task_event
from sonata_engine.workflow.events import WorkflowEvent
from sonata_engine.workflow.reporting import workflow_log

import nanolab.runner as runner_module
import nanolab.tui.app as tui_app
import nanolab.tui.workflow_controller as workflow_controller_module
from nanolab.tui import NanofaasTUI
from nanolab.tui.event_aggregator import WorkflowEventAggregator
from nanolab.tui.workflow import TuiWorkflowSink
from nanolab.tui.workflow_controller import TuiWorkflowController
from nanolab.workspace.paths import ToolPaths


@pytest.mark.parametrize("fail_builder", [False, True])
def test_live_dashboard_seeds_actual_runner_plan_before_execution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fail_builder: bool
) -> None:
    """Real runner builds publish future UUID-owned rows, including unrun work."""
    from nanolab.application.inputs import load_scenario
    from nanolab.config.environment import EnvironmentConfig

    scenario = load_scenario(Path("memory-heap-analysis-control-plane-container.yaml"))
    environment = EnvironmentConfig(provider="local")
    paths = ToolPaths.from_roots(
        tmp_path / "unused-product", tmp_path / "unused-tool", workspace_root=tmp_path
    )
    monkeypatch.setattr(tui_app, "default_tool_paths", lambda: paths)
    preview = tui_app.build_scenario_workflow(
        scenario, environment, paths=paths, dry_run=True
    )
    preview_ids = [task.task_id for task in preview.compile().tasks]
    runtime_ids: list[str] = []
    captured: list[WorkflowEventAggregator] = []
    before_execution = []

    @contextmanager
    def provision(*_args):
        sink = active_sink()
        assert sink is not None
        sink.emit(
            build_task_event(
                kind="task.passed",
                task_id="provision",
                title="Prepare host",
            )
        )
        workflow_log("Provisioning complete")
        yield

    def run(workflow, *, selection, **_kwargs):
        sink = active_sink()
        assert isinstance(sink, TuiWorkflowSink)
        captured.append(sink._aggregator)
        before_execution.append(sink._aggregator.snapshot())
        tasks = workflow.compile(select=selection).tasks
        runtime_ids.extend(task.task_id for task in tasks)
        # Replace execution only: runner construction and selected compilation are real.
        for index, task in enumerate(tasks):
            if fail_builder and index in (3, 4):
                continue  # consumer never runs; the failed builder was not acquired
            terminal = "task.failed" if fail_builder and index == 2 else "task.passed"
            for kind in ("task.started", terminal):
                sink.emit(
                    build_task_event(
                        kind=kind,
                        task_id=task.task_id,
                        title=task.task.title,
                    )
                )
        if fail_builder:
            raise RuntimeError("builder startup failed")

    monkeypatch.setattr(runner_module, "provisioning_context", provision)
    monkeypatch.setattr(runner_module, "_run_selected_workflow", run)
    # Heap verdict finalization belongs to execution, which this test replaces.
    monkeypatch.setattr(
        "nanolab.tasks.soak.workflow.finalize_soak_terminal", lambda *_args: None
    )
    monkeypatch.setattr(tui_app, "terminal_status", lambda _path: "PASS")
    listener = MagicMock()
    listener.input_is_tty = False
    monkeypatch.setattr(
        workflow_controller_module, "WorkflowKeyListener", lambda *_a, **_k: listener
    )
    app = NanofaasTUI(console=Console(file=StringIO(), width=120))
    app._execute_workflow(
        scenario,
        environment,
        Path("heap.yaml"),
        Path("local.yaml"),
        "Heap analysis",
        preview,
        False,
    )

    assert len(captured) == 1
    assert len(preview_ids) == len(runtime_ids) == 7
    assert preview_ids[2] != runtime_ids[2]
    assert preview_ids[4] != runtime_ids[4]
    assert [(p.task_id, p.status) for p in before_execution[0].phases] == [
        ("provision", "success"),
        *[(task_id, "pending") for task_id in runtime_ids],
    ]
    assert "Provisioning complete" in before_execution[0].logs
    phases = captured[0].snapshot().phases
    assert [phase.task_id for phase in phases] == ["provision", *runtime_ids]
    assert [phase.status for phase in phases] == (
        ["success"] * 3 + ["failed", "skipped", "skipped", "success", "success"]
        if fail_builder
        else ["success"] * 8
    )
    assert all(phase.finished_at is not None for phase in phases)
    assert not (set(preview_ids) - set(runtime_ids)) & {p.task_id for p in phases}


def _step(label: str) -> None:
    # The engine has no step() helper; the fakes emit the start event
    # through its builders.
    sink = active_sink()
    if sink is not None:
        sink.emit(build_task_event(kind="task.started", title=label))


@pytest.mark.parametrize("fail_callback", [False, True])
def test_runner_plan_callback_uses_selection_before_tasks_and_unwinds_on_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fail_callback: bool
) -> None:
    from sonata_engine import Workflow

    from nanolab.config import EnvironmentConfig, ScenarioConfig
    from nanolab.tasks.resource_tasks import call, resource_of

    events = []
    published = []
    scenario = ScenarioConfig(
        workflow="cli", backend="container", functions=["word-stats-java"]
    )
    environment = EnvironmentConfig(provider="local")
    paths = ToolPaths.from_roots(tmp_path, tmp_path, workspace_root=tmp_path)

    def build(*_args, **_kwargs):
        resource = resource_of(
            "Acquire fixture",
            lambda _: events.append("acquire"),
            lambda _i, _v: events.append("release"),
        )
        workflow = Workflow(workflow_id="callback")
        workflow.add(
            call("Run first", lambda _: events.append("first")), requires=(resource,)
        )
        workflow.add(
            call("Run second", lambda _: events.append("second")), requires=(resource,)
        )
        return workflow

    @contextmanager
    def provision(*_args):
        events.append("provision")
        try:
            yield
        finally:
            events.append("unwind")

    def on_plan(steps):
        published.extend(steps)
        events.append("plan")
        if fail_callback:
            raise RuntimeError("plan display failed")

    monkeypatch.setattr(runner_module, "build_scenario_workflow", build)
    monkeypatch.setattr(runner_module, "provisioning_context", provision)
    with (
        pytest.raises(RuntimeError, match="plan display failed")
        if fail_callback
        else nullcontext()
    ):
        runner_module.run_and_record(
            sink=None,
            scenario_config=scenario,
            environment_config=environment,
            scenario_path=Path("cli.yaml"),
            environment_path=None,
            paths=paths,
            keep=False,
            run_dir=None,
            only="run-second",
            on_plan=on_plan,
        )
    assert [(step.task_id, step.title) for step in published] == [
        ("001.acquire-fixture", "Acquire fixture"),
        ("002.run-second", "Run second"),
        ("003.release-fixture", "Release fixture"),
    ]
    assert events == (
        ["provision", "plan", "unwind"]
        if fail_callback
        else ["provision", "plan", "acquire", "second", "release", "unwind"]
    )


class ScriptedChooser:
    def __init__(self, answers: Iterator[str | type[KeyboardInterrupt]]) -> None:
        self._answers = answers
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, message: str, **kwargs: Any) -> str:
        self.calls.append((message, kwargs))
        answer = next(self._answers)
        if isinstance(answer, str):
            return answer
        raise KeyboardInterrupt


@pytest.fixture(autouse=True)
def _no_real_provisioning_or_tunnels(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail a test that reaches real provisioning; never open an SSH tunnel."""

    def refuse(*_args: object, **_kwargs: object) -> Any:
        raise AssertionError("unexpected real provisioning")

    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment", refuse
    )
    monkeypatch.setattr(
        "nanolab.application.execution.prometheus_over_ssh",
        lambda _environment, url, **_kwargs: nullcontext(url),
    )


@pytest.fixture(autouse=True)
def _runner_without_host_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the runner's host reads: checkout, git and executables."""
    monkeypatch.setattr(runner_module, "require_supported_runtimes", lambda *_a: None)
    monkeypatch.setattr(runner_module, "git_provenance", lambda _root: {})
    monkeypatch.setattr(runner_module, "missing_executables", lambda _names: [])
    # Menu tests use minimal fake configs; the real rules and record are
    # exercised by the tests that restore them.
    monkeypatch.setattr(runner_module, "check_run", lambda *_a, **_k: None)
    monkeypatch.setattr(runner_module, "_write_run_metadata", lambda *_a, **_k: None)


_CHECK_RUN = runner_module.check_run
_WRITE_RUN_METADATA = runner_module._write_run_metadata


def _patch_both(monkeypatch: pytest.MonkeyPatch, name: str, value: Any) -> None:
    """Patch a name in the TUI, which previews, and in the runner, which runs."""
    monkeypatch.setattr(tui_app, name, value)
    monkeypatch.setattr(runner_module, name, value)


class FakeSonataWorkflow:
    """Sonata-shaped fake: no `.tasks`, only `.compile().tasks`."""

    def __init__(
        self,
        *,
        on_run: Callable[[], None] | None = None,
        error: Exception | None = None,
        cleanup_tasks: list[Any] | None = None,
    ) -> None:
        self.keep = False
        self.run_calls = 0
        self._on_run = on_run
        self._error = error
        # Sonata compiles the teardown in; kept only because some tests still
        # hand one in to assert the TUI ignores it.
        self.cleanup_tasks = cleanup_tasks if cleanup_tasks is not None else []
        self._compiled_tasks = [
            SimpleNamespace(
                task_id="001.build-nanofaas-cli",
                task=SimpleNamespace(title="Build nanofaas-cli"),
            ),
            SimpleNamespace(
                task_id="002.list-functions",
                task=SimpleNamespace(title="List functions"),
            ),
        ]

    def compile(self, *, select: Selection | None = None) -> SimpleNamespace:
        return SimpleNamespace(tasks=self._compiled_tasks)

    def run(self, **kwargs: Any) -> None:
        self.run_calls += 1
        self.run_kwargs = kwargs
        if self._on_run is not None:
            self._on_run()
        if self._error is not None:
            raise self._error


class RecordingSink:
    def __init__(self) -> None:
        self.events: list[WorkflowEvent] = []
        self.planned_steps: list[TaskDefinition] = []

    def set_plan(self, steps: Sequence[TaskDefinition]) -> None:
        self.planned_steps = list(steps)

    def emit(self, event: WorkflowEvent) -> None:
        self.events.append(event)

    @contextmanager
    def status(self, label: str) -> Iterator[None]:
        yield


class RecordingController:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self._error = error
        self.sink = RecordingSink()

    def run_live_workflow(self, **kwargs: object) -> None:
        self.calls.append(kwargs)
        action = kwargs["action"]
        assert callable(action)
        with bind_workflow_sink(self.sink):
            try:
                action(None, self.sink)
            except Exception:
                if self._error is None:
                    raise
        if self._error is not None:
            raise self._error


class RecordingConsole:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object | None]] = []

    def clear(self) -> None:
        self.calls.append(("clear", None))

    def print(self, renderable: object) -> None:
        self.calls.append(("print", renderable))


class RecordingInput:
    def __init__(self, *, tty: bool) -> None:
        self.tty = tty
        self.read_calls: list[int] = []

    def isatty(self) -> bool:
        return self.tty

    def read(self, size: int = -1) -> str:
        self.read_calls.append(size)
        return "\n"


def _install_paths(monkeypatch: pytest.MonkeyPatch, root: Path) -> Path:
    environment_dir = root / "environments"
    environment_dir.mkdir(parents=True)
    environment_path = environment_dir / "local.yaml"
    environment_path.write_text("provider: local\n", encoding="utf-8")
    (root / "scenarios").mkdir()
    monkeypatch.setattr(tui_app, "discover_tool_root", lambda: root)
    monkeypatch.setattr(
        tui_app,
        "default_tool_paths",
        lambda: ToolPaths.from_roots(root, root, workspace_root=root),
    )
    return environment_path


# What a remote offload environment must declare: distinct edge and cloud.
_OFFLOAD_ROLES = {
    "stack": SimpleNamespace(name="edge", host=None),
    "cloud": SimpleNamespace(name="cloud", host=None),
}


def _install_workflow_helpers(
    monkeypatch: pytest.MonkeyPatch,
    *,
    environment_path: Path,
    workflow: object,
    scenario_kind: str = "offload-loadtest",
    backend: str = "k8s",
    provider: str = "local",
    calls: list[tuple[Any, ...]] | None = None,
) -> None:
    call_log = calls if calls is not None else []
    scenario = SimpleNamespace(
        workflow=scenario_kind, backend=backend, recipe_profile=None, functions=()
    )
    environment = SimpleNamespace(provider=provider, roles=_OFFLOAD_ROLES)

    def load_scenario(path: Path) -> object:
        call_log.append(("scenario", path))
        return scenario

    def load_environment(path: Path) -> object:
        call_log.append(("environment", path))
        assert path == environment_path
        return environment

    def build_workflow(
        loaded_scenario: object,
        loaded_environment: object,
        **kwargs: object,
    ) -> object:
        call_log.append(("workflow", loaded_scenario, loaded_environment, kwargs))
        return workflow

    monkeypatch.setattr(tui_app, "load_scenario", load_scenario)
    monkeypatch.setattr(tui_app, "load_environment", load_environment)
    _patch_both(monkeypatch, "build_scenario_workflow", build_workflow)


def test_tui_exits_from_the_main_menu() -> None:
    calls: list[str] = []

    def choose(message: str, **kwargs: object) -> str:
        calls.append(message)
        return "exit"

    NanofaasTUI(choose=choose).run()

    assert calls == ["What would you like to do?"]


def test_tui_dispatches_a_stable_scenario_filename() -> None:
    answers = iter(["cli", "container", "back", "exit"])
    dispatched: list[str] = []

    def choose(message: str, **kwargs: object) -> str:
        return next(answers)

    dispatch: Callable[[str], None] = dispatched.append
    NanofaasTUI(choose=choose, dispatch_scenario=dispatch).run()

    assert dispatched == ["cli-contract-container.yaml"]


def test_cli_menu_offers_container_and_kubernetes_provisioned_choices() -> None:
    assert [(choice.title, choice.value) for choice in tui_app.CLI_MENU] == [
        ("Container", "container"),
        ("Kubernetes (provisioned)", "kubernetes"),
    ]


def test_tools_inspect_selects_only_stable_scenarios_and_renders_validated_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_paths(monkeypatch, tmp_path)
    monkeypatch.delenv("NANOFAAS_ROOT", raising=False)
    monkeypatch.setattr(tui_app, "discover_tool_root", lambda: tmp_path)
    monkeypatch.setattr(
        tui_app,
        "default_tool_paths",
        lambda: (_ for _ in ()).throw(AssertionError("source root must stay deferred")),
    )
    loaded_paths: list[Path] = []

    class Scenario:
        def model_dump_json(self, *, by_alias: bool, indent: int) -> str:
            assert by_alias is True
            assert indent == 2
            return json.dumps(
                {
                    "workflow": "offload-loadtest",
                    "x-function": "echo",
                    "detail": "[/bold] literal [/]",
                },
                indent=indent,
            )

    def load_scenario(path: Path) -> Scenario:
        loaded_paths.append(path)
        return Scenario()

    monkeypatch.setattr(tui_app, "load_scenario", load_scenario)
    frame = object()
    frame_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        tui_app,
        "render_screen_frame",
        lambda **kwargs: frame_calls.append(kwargs) or frame,
    )
    console = RecordingConsole()
    chooser = ScriptedChooser(
        iter(["inspect", "deployment-lifecycle-container.yaml", "back"])
    )

    NanofaasTUI(
        choose=chooser,
        console=console,
        input_stream=RecordingInput(tty=False),
    )._dispatch_section("tools")

    scenario_choices = chooser.calls[1][1]["choices"]
    assert [choice.value for choice in scenario_choices] == [
        "deployment-lifecycle-container.yaml",
        "deployment-lifecycle-k8s.yaml",
        "edge-cloud-offload-contract.yaml",
        "cli-contract-container.yaml",
        "cli-contract-k8s.yaml",
        "autoscaling-cycle-k8s.yaml",
        "edge-cloud-offload-policy.yaml",
        "memory-soak-smoke-container.yaml",
        "memory-soak-sync-container.yaml",
    ]
    assert loaded_paths == [
        tmp_path / "scenarios" / "deployment-lifecycle-container.yaml"
    ]
    assert json.loads(str(frame_calls[0]["body"])) == {
        "workflow": "offload-loadtest",
        "x-function": "echo",
        "detail": "[/bold] literal [/]",
    }
    assert frame_calls[0]["title"] == "Inspect scenario"
    assert frame_calls[0]["breadcrumb"] == "Main / Tools / Inspect scenario"
    assert console.calls == [("clear", None), ("print", frame), ("clear", None)]


def test_tool_navigation_does_not_require_nanofaas_root(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    environment_dir = tmp_path / "environments"
    environment_dir.mkdir()
    (environment_dir / "local.yaml").write_text("provider: local\n", encoding="utf-8")
    scenarios_dir = tmp_path / "scenarios"
    scenarios_dir.mkdir()
    (scenarios_dir / "deployment-lifecycle-container.yaml").write_text(
        "workflow: offload\nbackend: container\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("NANOFAAS_ROOT", raising=False)
    monkeypatch.setattr(tui_app, "discover_tool_root", lambda: tmp_path)
    monkeypatch.setattr(
        tui_app,
        "default_tool_paths",
        lambda: (_ for _ in ()).throw(AssertionError("source root must stay deferred")),
    )

    chooser = ScriptedChooser(iter(["back"]))
    app = NanofaasTUI(choose=chooser)

    assert app._select_environment() is None
    assert chooser.calls[0][0] == "Environment"


@pytest.mark.parametrize(
    ("available", "expected"),
    [
        ({"docker", "ssh"}, "ok"),
        (set(), "missing executables: docker, ssh"),
    ],
)
def test_tools_doctor_reuses_cli_prerequisites_inside_shared_chrome(
    monkeypatch: pytest.MonkeyPatch,
    available: set[str],
    expected: str,
) -> None:
    missing = [name for name in ("docker", "ssh") if name not in available]
    shared_check = MagicMock(return_value=missing)
    monkeypatch.setattr(
        tui_app,
        "diagnostics",
        SimpleNamespace(missing_executables=shared_check),
        raising=False,
    )
    monkeypatch.setattr(
        tui_app,
        "shutil",
        SimpleNamespace(
            which=lambda _name: (_ for _ in ()).throw(
                AssertionError("TUI duplicated the executable check")
            )
        ),
        raising=False,
    )
    frame = object()
    frame_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        tui_app,
        "render_screen_frame",
        lambda **kwargs: frame_calls.append(kwargs) or frame,
    )
    console = RecordingConsole()
    input_stream = RecordingInput(tty=True)
    chooser = ScriptedChooser(iter(["doctor", "back"]))

    NanofaasTUI(
        choose=chooser,
        console=console,
        input_stream=input_stream,
    )._dispatch_section("tools")

    shared_check.assert_called_once_with()
    assert len(frame_calls) == 1
    assert str(frame_calls[0].pop("body")) == expected
    assert frame_calls[0] == {
        "title": "Doctor",
        "breadcrumb": "Main / Tools / Doctor",
        "footer_hint": "Press Enter to continue",
    }
    assert input_stream.read_calls == [1]
    assert console.calls == [("clear", None), ("print", frame), ("clear", None)]


def test_static_plain_text_is_rendered_literally_without_rich_markup() -> None:
    output = StringIO()
    console = Console(file=output, width=100, color_system=None)
    body = "[/bold] literal [/]"

    NanofaasTUI(
        console=console,
        input_stream=StringIO(),
    )._show_static("Error", "Main / Error", body)

    assert body in output.getvalue()


def test_plan_uses_cli_helpers_and_renders_without_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    workflow = FakeSonataWorkflow()
    helper_calls: list[tuple[Any, ...]] = []
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=workflow,
        calls=helper_calls,
    )
    frame = object()
    frame_calls: list[dict[str, object]] = []

    def render_frame(**kwargs: object) -> object:
        frame_calls.append(kwargs)
        return frame

    monkeypatch.setattr(tui_app, "render_screen_frame", render_frame)
    console = RecordingConsole()
    input_stream = RecordingInput(tty=False)
    chooser = ScriptedChooser(iter([str(environment_path), "plan"]))

    NanofaasTUI(
        choose=chooser,
        controller=RecordingController(),
        console=console,
        input_stream=input_stream,
    )._workflow_menu("cli-contract-container.yaml")

    assert [call[0] for call in helper_calls] == ["scenario", "environment", "workflow"]
    assert helper_calls[0] == (
        "scenario",
        tmp_path / "scenarios" / "cli-contract-container.yaml",
    )
    assert workflow.run_calls == 0
    assert len(frame_calls) == 1
    assert frame_calls[0]["title"] == "CLI"
    assert isinstance(frame_calls[0]["body"], Table)
    assert console.calls == [("clear", None), ("print", frame), ("clear", None)]
    assert input_stream.read_calls == []


def test_static_plan_acknowledges_only_for_an_input_tty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=FakeSonataWorkflow(),
    )
    frame = object()
    frame_calls: list[dict[str, object]] = []

    def render_frame(**kwargs: object) -> object:
        frame_calls.append(kwargs)
        return frame

    monkeypatch.setattr(tui_app, "render_screen_frame", render_frame)
    console = RecordingConsole()
    input_stream = RecordingInput(tty=True)

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "plan"])),
        controller=RecordingController(),
        console=console,
        input_stream=input_stream,
    )._workflow_menu("cli-contract-container.yaml")

    assert console.calls == [("clear", None), ("print", frame), ("clear", None)]
    assert frame_calls[0]["footer_hint"] == "Press Enter to continue"
    assert input_stream.read_calls == [1]


def test_configuration_error_uses_the_shared_branded_static_view(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(
        tui_app,
        "load_scenario",
        lambda _path: (_ for _ in ()).throw(ValueError("invalid scenario")),
    )
    frame = object()
    frame_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        tui_app,
        "render_screen_frame",
        lambda **kwargs: frame_calls.append(kwargs) or frame,
    )
    console = RecordingConsole()

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "plan"])),
        console=console,
        input_stream=RecordingInput(tty=False),
    )._workflow_menu("cli-contract-container.yaml")

    assert frame_calls[0]["title"] == "Configuration error"
    assert frame_calls[0]["breadcrumb"] == "Main / CLI"
    assert str(frame_calls[0]["body"]) == "invalid scenario"
    assert console.calls == [("clear", None), ("print", frame), ("clear", None)]


def test_run_preview_error_uses_static_view_without_starting_live_dashboard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=FakeSonataWorkflow(),
    )
    _patch_both(
        monkeypatch,
        "build_scenario_workflow",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("preview failed")),
    )
    frame = object()
    frame_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        tui_app,
        "render_screen_frame",
        lambda **kwargs: frame_calls.append(kwargs) or frame,
    )
    console = RecordingConsole()
    controller = RecordingController()

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "run", "cleanup"])),
        controller=controller,
        console=console,
        input_stream=RecordingInput(tty=False),
    )._workflow_menu("cli-contract-container.yaml")

    assert frame_calls[0]["title"] == "Preview error"
    assert str(frame_calls[0]["body"]) == "preview failed"
    assert controller.calls == []
    assert console.calls == [("clear", None), ("print", frame), ("clear", None)]


def test_run_passes_exact_summary_without_seeding_preview_to_live_controller(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    workflow = FakeSonataWorkflow()
    observers = (object(),)
    helper_calls: list[tuple[Any, ...]] = []
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=workflow,
        backend="container",
        calls=helper_calls,
    )
    monkeypatch.setattr(
        runner_module, "scenario_observers", lambda _scenario_path: observers
    )
    controller = RecordingController()

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "run", "cleanup"])),
        controller=controller,
    )._workflow_menu("cli-contract-container.yaml")

    assert len(controller.calls) == 1
    assert controller.calls[0]["title"] == "CLI"
    assert controller.calls[0]["planned_steps"] is None
    assert controller.calls[0]["summary_lines"] == [
        "Scenario: cli-contract-container.yaml",
        "Environment: local.yaml",
        "Cleanup: cleanup",
    ]
    assert workflow.run_calls == 1
    assert workflow.run_kwargs["select"] == Selection()
    assert workflow.run_kwargs["observers"] == observers
    assert workflow.run_kwargs["journal"].path.name == "workflow.jsonl"
    assert workflow.run_kwargs["resume"] is False
    assert workflow.run_kwargs["verifiers"] == {}
    loaded_scenario = next(call[1] for call in helper_calls if call[0] == "workflow")
    assert loaded_scenario.backend == "container"


def test_sonata_live_run_does_not_assume_preview_ids_match_execution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    workflow = FakeSonataWorkflow()
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=workflow,
        scenario_kind="cli",
        backend="container",
    )
    controller = RecordingController()

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "run", "cleanup"])),
        controller=controller,
    )._workflow_menu("cli-contract-container.yaml")

    assert controller.calls[0]["planned_steps"] is None


def test_loadtest_resolves_urls_before_building_workflow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    workflow = FakeSonataWorkflow()
    calls: list[tuple[Any, ...]] = []
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=workflow,
        scenario_kind="loadtest",
        calls=calls,
    )

    def resolve(environment: object, **kwargs: object) -> tuple[str, str]:
        calls.append(("resolve", environment, kwargs))
        return "http://control-plane", "http://prometheus"

    monkeypatch.setattr(tui_app, "resolve_loadtest_urls", resolve)
    monkeypatch.setattr("nanolab.application.execution.resolve_loadtest_urls", resolve)

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "plan"])),
        controller=RecordingController(),
        console=RecordingConsole(),
        input_stream=RecordingInput(tty=False),
    )._workflow_menu("autoscaling-cycle-k8s.yaml")

    call_names = [call[0] for call in calls]
    assert call_names == ["scenario", "environment", "resolve", "workflow"]
    assert calls[2][2] == {"dry_run": True}
    assert calls[3][3]["control_plane_url"] == "http://control-plane"
    assert calls[3][3]["prometheus_url"] == "http://prometheus"


def test_local_run_never_offers_or_enters_provisioning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=FakeSonataWorkflow(),
    )
    provision_calls: list[object] = []
    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment",
        lambda *args, **kwargs: provision_calls.append((args, kwargs)),
    )
    chooser = ScriptedChooser(iter([str(environment_path), "run", "cleanup"]))

    NanofaasTUI(choose=chooser, controller=RecordingController())._workflow_menu(
        "cli-contract-container.yaml"
    )

    assert "Provision environment?" not in [message for message, _ in chooser.calls]
    assert provision_calls == []


def test_container_cli_rejects_non_local_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    helper_calls: list[tuple[Any, ...]] = []
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=FakeSonataWorkflow(),
        scenario_kind="cli",
        backend="container",
        provider="multipass",
        calls=helper_calls,
    )
    frame_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        tui_app,
        "render_screen_frame",
        lambda **kwargs: frame_calls.append(kwargs) or object(),
    )
    controller = RecordingController()

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "run", "cleanup"])),
        controller=controller,
        console=RecordingConsole(),
        input_stream=RecordingInput(tty=False),
    )._workflow_menu("cli-contract-container.yaml")

    assert [call[0] for call in helper_calls] == ["scenario", "environment"]
    assert frame_calls[0]["title"] == "Configuration error"
    assert str(frame_calls[0]["body"]) == ("container cli runs on local, not multipass")
    assert controller.calls == []


def test_container_cli_rejects_keep(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    helper_calls: list[tuple[Any, ...]] = []
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=FakeSonataWorkflow(),
        scenario_kind="cli",
        backend="container",
        calls=helper_calls,
    )
    frame_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        tui_app,
        "render_screen_frame",
        lambda **kwargs: frame_calls.append(kwargs) or object(),
    )
    controller = RecordingController()

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "run", "keep"])),
        controller=controller,
        console=RecordingConsole(),
        input_stream=RecordingInput(tty=False),
    )._workflow_menu("cli-contract-container.yaml")

    assert [call[0] for call in helper_calls] == ["scenario", "environment"]
    assert frame_calls[0]["title"] == "Configuration error"
    assert str(frame_calls[0]["body"]) == (
        "--keep is not supported for a cli container scenario"
    )
    assert controller.calls == []


def test_kubernetes_provisioned_rejects_local_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    helper_calls: list[tuple[Any, ...]] = []
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=FakeSonataWorkflow(),
        scenario_kind="cli",
        backend="k8s",
        calls=helper_calls,
    )
    frame_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        tui_app,
        "render_screen_frame",
        lambda **kwargs: frame_calls.append(kwargs) or object(),
    )
    controller = RecordingController()

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "run", "cleanup"])),
        controller=controller,
        console=RecordingConsole(),
        input_stream=RecordingInput(tty=False),
    )._workflow_menu("cli-contract-k8s.yaml")

    assert [call[0] for call in helper_calls] == ["scenario", "environment"]
    assert "k8s cli runs on multipass" in str(frame_calls)
    assert controller.calls == []


def test_kubernetes_provisioned_run_skips_provision_menu_forces_provision_and_avoids_legacy_provisioning(  # noqa: E501 - the test name cannot be wrapped
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    workflow = FakeSonataWorkflow()
    helper_calls: list[tuple[Any, ...]] = []
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=workflow,
        scenario_kind="cli",
        backend="k8s",
        provider="multipass",
        calls=helper_calls,
    )
    provision_calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment",
        lambda *args, **kwargs: provision_calls.append((args, kwargs)),
    )
    controller = RecordingController()
    chooser = ScriptedChooser(iter([str(environment_path), "run", "cleanup"]))

    NanofaasTUI(choose=chooser, controller=controller)._workflow_menu(
        "cli-contract-k8s.yaml"
    )

    # No "Provision environment?" question anywhere in the flow.
    assert [message for message, _ in chooser.calls] == [
        "Environment",
        "Action",
        "Cleanup policy",
    ]
    # Never enters the legacy provision_environment context manager: the
    # compiled Sonata plan owns VM/Helm lifecycle for this path.
    assert provision_calls == []
    workflow_calls = [call for call in helper_calls if call[0] == "workflow"]
    assert len(workflow_calls) == 2  # preview build + real run build
    assert workflow.run_calls == 1
    assert controller.calls[0]["summary_lines"] == [
        "Scenario: cli-contract-k8s.yaml",
        "Environment: local.yaml",
        "Cleanup: cleanup",
    ]
    # Preview is independently rebuilt; runtime events supply the live IDs.
    assert controller.calls[0]["planned_steps"] is None


def test_kubernetes_provisioned_keep_sets_keep_without_entering_legacy_provisioning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    preview = FakeSonataWorkflow()
    workflow = FakeSonataWorkflow()
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=preview,
        scenario_kind="cli",
        backend="k8s",
        provider="multipass",
    )
    workflows = iter([preview, workflow])
    _patch_both(
        monkeypatch, "build_scenario_workflow", lambda *args, **kwargs: next(workflows)
    )
    provision_calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment",
        lambda *args, **kwargs: provision_calls.append((args, kwargs)),
    )
    controller = RecordingController()

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "run", "keep"])),
        controller=controller,
    )._workflow_menu("cli-contract-k8s.yaml")

    assert provision_calls == []
    assert preview.keep is False
    assert preview.run_calls == 0
    assert workflow.keep is True
    assert workflow.run_calls == 1
    assert controller.calls[0]["summary_lines"] == [
        "Scenario: cli-contract-k8s.yaml",
        "Environment: local.yaml",
        "Cleanup: keep",
    ]


def test_kubernetes_provisioned_back_from_cleanup_returns_to_action(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=FakeSonataWorkflow(),
        scenario_kind="cli",
        backend="k8s",
        provider="multipass",
    )
    chooser = ScriptedChooser(
        iter([str(environment_path), "run", "back", "back", "back"])
    )

    NanofaasTUI(choose=chooser, controller=RecordingController())._workflow_menu(
        "cli-contract-k8s.yaml"
    )

    # Back from Cleanup returns straight to Action (the "Provision environment?"
    # state is never inserted for this path), and this is not local-environment
    # behavior leaking in: the environment here is "multipass".
    assert [message for message, _ in chooser.calls] == [
        "Environment",
        "Action",
        "Cleanup policy",
        "Action",
        "Environment",
    ]


def test_non_local_run_enters_existing_provisioning_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    workflow = FakeSonataWorkflow()
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=workflow,
        provider="multipass",
    )
    lifecycle: list[tuple[Any, ...]] = []

    @contextmanager
    def provision(*args: object, **kwargs: object) -> Iterator[None]:
        lifecycle.append(("enter", args, kwargs))
        yield
        lifecycle.append(("exit",))

    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment", provision
    )

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "run", "cleanup"])),
        controller=RecordingController(),
    )._workflow_menu("cli-contract-container.yaml")

    assert [event[0] for event in lifecycle] == ["enter", "exit"]
    assert workflow.run_calls == 1


def test_nonlocal_loadtest_runs_provision_build_and_cleanup_inside_live_sink(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    events: list[tuple[Any, ...]] = []
    preview = FakeSonataWorkflow()
    workflow = FakeSonataWorkflow(on_run=lambda: events.append(("run",)))
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=preview,
        scenario_kind="loadtest",
        backend="k8s",
        provider="multipass",
        calls=events,
    )

    build_count = 0

    def resolve(environment: object, **kwargs: object) -> tuple[str, str]:
        label = "resolve-preview" if kwargs.get("dry_run") else "resolve-live"
        events.append((label,))
        return "http://control-plane", "http://prometheus"

    def build(*args: object, **kwargs: object) -> FakeSonataWorkflow:
        nonlocal build_count
        build_count += 1
        label = "workflow-preview" if build_count == 1 else "workflow-live"
        events.append((label,))
        return preview if build_count == 1 else workflow

    @contextmanager
    def provision(*args: object, **kwargs: object) -> Iterator[None]:
        events.append(("provision-enter",))
        _step("Provision stack")
        yield
        events.append(("provision-cleanup",))
        workflow_log("cleanup complete")
        events.append(("provision-exit",))

    class OrderingController:
        def __init__(self) -> None:
            self.sink = RecordingSink()

        def run_live_workflow(self, **kwargs: object) -> None:
            events.append(("live",))
            action = kwargs["action"]
            assert callable(action)
            # Provisioning and runtime events populate rows without preview IDs.
            assert kwargs["planned_steps"] is None
            with bind_workflow_sink(self.sink):
                action(None, self.sink)
            events.append(("live-final",))

    controller = OrderingController()
    monkeypatch.setattr(tui_app, "resolve_loadtest_urls", resolve)
    monkeypatch.setattr("nanolab.application.execution.resolve_loadtest_urls", resolve)
    _patch_both(monkeypatch, "build_scenario_workflow", build)
    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment", provision
    )

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "run", "cleanup"])),
        controller=controller,
    )._workflow_menu("autoscaling-cycle-k8s.yaml")

    assert [event[0] for event in events] == [
        "scenario",
        "environment",
        "resolve-preview",
        "workflow-preview",
        "live",
        "provision-enter",
        "resolve-live",
        "workflow-live",
        "run",
        "provision-cleanup",
        "provision-exit",
        "live-final",
    ]
    assert preview.run_calls == 0
    assert workflow.run_calls == 1
    assert [
        (event.kind, event.title, event.line) for event in controller.sink.events
    ] == [
        ("task.started", "Provision stack", ""),
        ("log.line", "", "cleanup complete"),
    ]


def test_provision_cleanup_error_reaches_real_controller_dashboard_and_acknowledgment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    workflow = FakeSonataWorkflow()
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=workflow,
        provider="multipass",
    )

    @contextmanager
    def provision(*args: object, **kwargs: object) -> Iterator[None]:
        _step("Provision stack")
        try:
            yield
        finally:
            workflow_log("cleanup started")
            raise RuntimeError("cleanup failed")

    emitted: list[WorkflowEvent] = []
    original_emit = TuiWorkflowSink.emit

    def record_emit(self: TuiWorkflowSink, event: WorkflowEvent) -> None:
        emitted.append(event)
        original_emit(self, event)

    live = MagicMock()
    live.__enter__.return_value = live
    live.__exit__.return_value = False
    listener = MagicMock()
    listener.input_is_tty = True
    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment", provision
    )
    monkeypatch.setattr(TuiWorkflowSink, "emit", record_emit)
    monkeypatch.setattr(
        workflow_controller_module, "Live", MagicMock(return_value=live)
    )
    monkeypatch.setattr(
        workflow_controller_module,
        "WorkflowKeyListener",
        MagicMock(return_value=listener),
    )
    controller = TuiWorkflowController(console=MagicMock())

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "run", "cleanup"])),
        controller=controller,
    )._workflow_menu("cli-contract-container.yaml")

    assert [(event.kind, event.title, event.line) for event in emitted[:2]] == [
        ("task.started", "Provision stack", ""),
        ("log.line", "", "cleanup started"),
    ]
    assert emitted[-1].kind == "task.failed"
    assert emitted[-1].detail == "cleanup failed"
    listener.wait_for_acknowledgment.assert_called_once_with()
    assert workflow.run_calls == 1


def test_keep_applies_to_provisioning_and_workflow_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    preview = FakeSonataWorkflow()
    workflow = FakeSonataWorkflow()
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=preview,
        provider="multipass",
    )
    workflows = iter([preview, workflow])
    _patch_both(
        monkeypatch, "build_scenario_workflow", lambda *args, **kwargs: next(workflows)
    )
    provision_kwargs: list[dict[str, object]] = []

    @contextmanager
    def provision(*args: object, **kwargs: object) -> Iterator[None]:
        provision_kwargs.append(kwargs)
        yield

    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment", provision
    )

    NanofaasTUI(
        choose=ScriptedChooser(iter([str(environment_path), "run", "keep"])),
        controller=RecordingController(),
    )._workflow_menu("cli-contract-container.yaml")

    assert provision_kwargs[0]["keep"] is True
    assert preview.keep is False
    assert preview.run_calls == 0
    assert workflow.keep is True
    assert workflow.run_calls == 1


def test_remote_environment_runs_with_automatic_provisioning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    local_path = _install_paths(monkeypatch, tmp_path)
    remote_path = local_path.parent / "remote.yaml"
    remote_path.write_text("provider: multipass\n", encoding="utf-8")
    workflow = FakeSonataWorkflow()
    monkeypatch.setattr(
        tui_app,
        "load_scenario",
        lambda _path: SimpleNamespace(
            workflow="offload-loadtest",
            backend="k8s",
            recipe_profile=None,
            functions=(),
        ),
    )
    monkeypatch.setattr(
        tui_app,
        "load_environment",
        lambda path: SimpleNamespace(
            provider="multipass" if path == remote_path else "local",
            roles=_OFFLOAD_ROLES,
        ),
    )
    _patch_both(
        monkeypatch, "build_scenario_workflow", lambda *args, **kwargs: workflow
    )
    provision_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment",
        lambda *args, **kwargs: provision_calls.append((args, kwargs)) or nullcontext(),
    )
    controller = RecordingController()
    chooser = ScriptedChooser(
        iter(
            [
                str(remote_path),
                "run",
                "provision",
                "back",
                "back",
                "back",
                str(local_path),
                "run",
                "cleanup",
            ]
        )
    )

    NanofaasTUI(choose=chooser, controller=controller)._workflow_menu(
        "cli-contract-container.yaml"
    )

    assert len(provision_calls) == 1
    assert workflow.run_calls == 1
    assert controller.calls[0]["summary_lines"] == [
        "Scenario: cli-contract-container.yaml",
        "Environment: remote.yaml",
        "Cleanup: cleanup",
    ]


def test_workflow_failure_returns_to_the_previous_submenu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    workflow = FakeSonataWorkflow(error=RuntimeError("workflow failed"))
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=workflow,
    )
    chooser = ScriptedChooser(
        iter(
            [
                "cli",
                "container",
                str(environment_path),
                "run",
                "cleanup",
                "back",
                "exit",
            ]
        )
    )

    NanofaasTUI(choose=chooser, controller=RecordingController()).run()

    assert [message for message, _ in chooser.calls].count("CLI") == 2
    assert chooser.calls[-1][0] == "What would you like to do?"


def test_environment_selection_offers_only_available_executable_yaml_configs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    environment_dir = environment_path.parent
    (environment_dir / "azure.yaml").write_text("provider: azure\n", encoding="utf-8")
    (environment_dir / "azure.yaml.example").write_text("example\n", encoding="utf-8")
    (environment_dir / "proxmox.example.yaml").write_text("example\n", encoding="utf-8")
    chooser = ScriptedChooser(iter([str(environment_path)]))

    selected = NanofaasTUI(choose=chooser)._select_environment()

    assert selected == environment_path
    offered = chooser.calls[0][1]["choices"]
    assert [choice.value for choice in offered] == [
        str(environment_dir / "azure.yaml"),
        str(environment_path),
    ]
    assert all(".example" not in choice.value for choice in offered)


def test_environment_selection_offers_provider_setup_when_templates_exist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    environment_dir = environment_path.parent
    (environment_dir / "azure.yaml.example").write_text("example\n", encoding="utf-8")
    (environment_dir / "proxmox.yaml.example").write_text("example\n", encoding="utf-8")
    chooser = ScriptedChooser(iter([str(environment_path)]))

    NanofaasTUI(choose=chooser)._select_environment()

    offered = chooser.calls[0][1]["choices"]
    assert [choice.value for choice in offered] == [
        str(environment_path),
        "setup:azure",
        "setup:proxmox",
    ]
    assert [choice.title for choice in offered[1:]] == [
        "Azure (setup required)",
        "Proxmox (setup required)",
    ]
    assert all(".yaml.example" not in choice.value for choice in offered)


def test_environment_selection_suppresses_provider_setup_for_executable_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    environment_dir = environment_path.parent
    for provider in ("azure", "proxmox"):
        (environment_dir / f"{provider}.yaml.example").write_text(
            "example\n", encoding="utf-8"
        )
        (environment_dir / f"{provider}.yaml").write_text(
            f"provider: {provider}\n", encoding="utf-8"
        )
    chooser = ScriptedChooser(iter([str(environment_path)]))

    NanofaasTUI(choose=chooser)._select_environment()

    offered = chooser.calls[0][1]["choices"]
    assert [choice.value for choice in offered] == [
        str(environment_dir / "azure.yaml"),
        str(environment_path),
        str(environment_dir / "proxmox.yaml"),
    ]
    assert all(not choice.value.startswith("setup:") for choice in offered)


def test_provider_setup_ignores_directories_at_file_boundaries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    environment_dir = environment_path.parent
    (environment_dir / "azure.yaml.example").write_text("example\n", encoding="utf-8")
    (environment_dir / "azure.yaml").mkdir()
    (environment_dir / "proxmox.yaml.example").mkdir()
    chooser = ScriptedChooser(iter([str(environment_path)]))

    NanofaasTUI(choose=chooser)._select_environment()

    offered_values = [choice.value for choice in chooser.calls[0][1]["choices"]]
    assert offered_values == [str(environment_path), "setup:azure"]
    assert str(environment_dir / "azure.yaml") not in offered_values
    assert "setup:proxmox" not in offered_values


def test_provider_setup_guidance_returns_to_rebuilt_environment_picker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    environment_dir = environment_path.parent
    (environment_dir / "azure.yaml.example").write_text("example\n", encoding="utf-8")
    (environment_dir / "proxmox.yaml.example").write_text("example\n", encoding="utf-8")
    chooser = ScriptedChooser(
        iter(["setup:azure", "setup:proxmox", str(environment_path)])
    )
    screens: list[tuple[str, str, str]] = []
    tui = NanofaasTUI(choose=chooser)

    def show_static(title: str, breadcrumb: str, body: str) -> None:
        screens.append((title, breadcrumb, body))
        if title == "Azure setup required":
            (environment_dir / "azure.yaml").write_text(
                "provider: azure\n", encoding="utf-8"
            )

    monkeypatch.setattr(
        tui,
        "_show_static",
        show_static,
    )

    selected = tui._select_environment()

    assert selected == environment_path
    assert len(chooser.calls) == 3
    assert all(call[0] == "Environment" for call in chooser.calls)
    second_picker_values = [choice.value for choice in chooser.calls[1][1]["choices"]]
    assert str(environment_dir / "azure.yaml") in second_picker_values
    assert "setup:azure" not in second_picker_values
    assert "setup:proxmox" in second_picker_values
    assert [screen[1] for screen in screens] == [
        "Main / Environment",
        "Main / Environment",
    ]
    azure_body = screens[0][2]
    assert (
        f"Copy {environment_dir / 'azure.yaml.example'} "
        f"to {tui_app.operator_workspace_root() / 'environments/azure.yaml'}."
        in azure_body
    )
    assert all(
        value in azure_body for value in ("provider", "ssh_key_path", "az login")
    )
    proxmox_body = screens[1][2]
    assert (
        f"Copy {environment_dir / 'proxmox.yaml.example'} "
        f"to {tui_app.operator_workspace_root() / 'environments/proxmox.yaml'}."
        in proxmox_body
    )
    assert all(
        value in proxmox_body
        for value in (
            "host",
            "node",
            "template_id",
            "ssh_key_path",
            "password_env",
            "PROXMOX_PASSWORD",
        )
    )


def test_provider_setup_never_loads_template_as_executable_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    (environment_path.parent / "azure.yaml.example").write_text(
        "provider: azure\n", encoding="utf-8"
    )
    loaded_paths: list[Path] = []
    workflow = FakeSonataWorkflow()
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=workflow,
        calls=[],
    )

    def load_environment(path: Path) -> object:
        loaded_paths.append(path)
        return SimpleNamespace(provider="local")

    monkeypatch.setattr(tui_app, "load_environment", load_environment)
    chooser = ScriptedChooser(iter(["setup:azure", str(environment_path), "plan"]))
    tui = NanofaasTUI(choose=chooser)
    monkeypatch.setattr(tui, "_show_static", lambda *args, **kwargs: None)

    tui._workflow_menu("cli-contract-container.yaml")

    assert loaded_paths == [environment_path]
    assert all(not path.name.endswith(".yaml.example") for path in loaded_paths)


@pytest.mark.parametrize(
    ("provider", "answers", "expected_messages"),
    [
        ("local", ["back"], ["Environment"]),
        (
            "local",
            ["environment", "back", "back"],
            ["Environment", "Action", "Environment"],
        ),
        (
            "multipass",
            ["environment", "run", "back", "back", "back"],
            ["Environment", "Action", "Cleanup policy", "Action", "Environment"],
        ),
        (
            "multipass",
            ["environment", "run", "back", "back", "back", "back"],
            [
                "Environment",
                "Action",
                "Cleanup policy",
                "Action",
                "Environment",
            ],
        ),
        (
            "local",
            ["environment", "run", "back", "back", "back"],
            ["Environment", "Action", "Cleanup policy", "Action", "Environment"],
        ),
    ],
    ids=[
        "environment-to-scenario",
        "action-to-environment",
        "provision-to-action",
        "nonlocal-cleanup-to-provision",
        "local-cleanup-to-action",
    ],
)
def test_workflow_back_navigation_returns_to_exact_parent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    provider: str,
    answers: list[str],
    expected_messages: list[str],
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=FakeSonataWorkflow(),
        provider=provider,
    )
    resolved_answers = iter(
        str(environment_path) if answer == "environment" else answer
        for answer in answers
    )
    chooser = ScriptedChooser(resolved_answers)

    NanofaasTUI(choose=chooser, controller=RecordingController())._workflow_menu(
        "cli-contract-container.yaml"
    )

    assert [message for message, _ in chooser.calls] == expected_messages
    assert all(kwargs["include_back"] is True for _, kwargs in chooser.calls)
    assert all(kwargs["escape_value"] == "back" for _, kwargs in chooser.calls)


def test_environment_back_returns_to_the_scenario_submenu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_paths(monkeypatch, tmp_path)
    chooser = ScriptedChooser(iter(["cli", "container", "back", "back", "exit"]))

    NanofaasTUI(choose=chooser).run()

    assert [message for message, _ in chooser.calls] == [
        "What would you like to do?",
        "CLI",
        "Environment",
        "CLI",
        "What would you like to do?",
    ]


@pytest.mark.parametrize(
    ("provider", "answers", "expected_messages"),
    [
        ("local", [KeyboardInterrupt], ["Environment"]),
        ("local", ["environment", KeyboardInterrupt], ["Environment", "Action"]),
        (
            "multipass",
            ["environment", "run", KeyboardInterrupt],
            ["Environment", "Action", "Cleanup policy"],
        ),
        (
            "local",
            ["environment", "run", KeyboardInterrupt],
            ["Environment", "Action", "Cleanup policy"],
        ),
    ],
    ids=["environment", "action", "nonlocal-cleanup", "local-cleanup"],
)
def test_ctrl_c_from_every_workflow_depth_propagates_to_exit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    provider: str,
    answers: list[str | type[KeyboardInterrupt]],
    expected_messages: list[str],
) -> None:
    environment_path = _install_paths(monkeypatch, tmp_path)
    _install_workflow_helpers(
        monkeypatch,
        environment_path=environment_path,
        workflow=FakeSonataWorkflow(),
        provider=provider,
    )
    resolved_answers = iter(
        [
            "cli",
            "container",
            *(
                str(environment_path) if answer == "environment" else answer
                for answer in answers
            ),
        ]
    )
    chooser = ScriptedChooser(resolved_answers)

    NanofaasTUI(choose=chooser, controller=RecordingController()).run()

    assert [message for message, _ in chooser.calls] == [
        "What would you like to do?",
        "CLI",
        *expected_messages,
    ]


def test_cli_plan_rows_come_from_the_compiled_sonata_workflow() -> None:
    workflow = MagicMock()
    workflow.compile.return_value.tasks = [
        SimpleNamespace(
            task_id="001.build-nanofaas-cli",
            task=SimpleNamespace(title="Build nanofaas-cli"),
        ),
        SimpleNamespace(
            task_id="002.list-functions",
            task=SimpleNamespace(title="List functions"),
        ),
    ]
    rows = NanofaasTUI(controller=RecordingController())._plan_rows(workflow)

    assert rows == [
        ("001.build-nanofaas-cli", "Build nanofaas-cli"),
        ("002.list-functions", "List functions"),
    ]


def test_every_workflow_menu_action_has_a_scenario() -> None:
    """A choice without a scenario silently returned to the menu."""
    missing = [
        (section, choice.value)
        for section, menu in tui_app._SECTION_MENUS.items()
        if section != "tools"
        for choice in menu
        if (section, choice.value) not in tui_app._SCENARIO_FILES
    ]
    assert missing == []


def _tui_live_run(
    monkeypatch: pytest.MonkeyPatch, scenario_name: str
) -> list[tuple[Any, ...]]:
    """Run the TUI's live path on Multipass with every external effect recorded."""
    from nanolab.application.inputs import load_scenario
    from nanolab.config import EnvironmentConfig

    calls: list[tuple[Any, ...]] = []

    @contextmanager
    def provision(*_args: object, **_kwargs: object) -> Iterator[None]:
        calls.append(("provision",))
        yield

    @contextmanager
    def tunnel(_environment: object, url: str, **kwargs: object) -> Iterator[str]:
        calls.append(("tunnel", url, kwargs))
        yield "http://127.0.0.1:19090"

    def resolve(_environment: object, **kwargs: object) -> tuple[str, str]:
        calls.append(("resolve", kwargs))
        return "http://10.0.0.2:30080", "http://10.0.0.2:30090"

    def build(_scenario: object, _environment: object, **kwargs: object) -> Any:
        calls.append(("build", kwargs))
        return FakeSonataWorkflow()

    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment", provision
    )
    # The TUI's own binding, until it shares the CLI's provisioning.
    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment",
        provision,
        raising=False,
    )
    monkeypatch.setattr("nanolab.application.execution.prometheus_over_ssh", tunnel)
    monkeypatch.setattr("nanolab.application.execution.resolve_loadtest_urls", resolve)
    monkeypatch.setattr(tui_app, "resolve_loadtest_urls", resolve)
    _patch_both(monkeypatch, "build_scenario_workflow", build)
    monkeypatch.setattr(runner_module, "scenario_observers", lambda *_args: ())
    # Pure test: no NanoFaaS checkout is needed, so none is required.
    monkeypatch.setattr(
        tui_app,
        "default_tool_paths",
        lambda: ToolPaths.from_roots(
            Path("/unused"), Path("/unused"), workspace_root=Path("/unused")
        ),
    )
    environment = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
    )
    NanofaasTUI(controller=RecordingController())._run_current_workflow(
        load_scenario(Path(scenario_name)), environment, Path(scenario_name), False
    )
    return calls


def test_a_tui_load_test_reaches_prometheus_through_the_cli_tunnel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _tui_live_run(monkeypatch, "autoscaling-cycle-k8s.yaml")
    assert [call[0] for call in calls] == ["provision", "resolve", "tunnel", "build"]
    assert calls[1][1]["backend"] == "k8s"
    assert calls[3][1]["prometheus_url"] == "http://127.0.0.1:19090"
    assert calls[3][1]["control_plane_url"] == "http://10.0.0.2:30080"


def test_a_tui_one_shot_run_provisions_no_legacy_stack(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _tui_live_run(monkeypatch, "one-shot-experiment.yaml")
    assert [call[0] for call in calls] == ["build"]


def test_a_tui_containerd_soak_provisions_and_seals_the_terminal_after_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The TUI rejected Multipass and skipped the containerd terminal seal."""
    import json

    from nanolab.application.inputs import load_scenario
    from nanolab.config import EnvironmentConfig
    from nanolab.tasks.soak.workflow import write_measurement_verdict

    calls: list[str] = []
    run_dirs: list[Path] = []

    @contextmanager
    def provision(*_args: object, **_kwargs: object) -> Iterator[None]:
        calls.append("provision")
        try:
            yield
        finally:
            calls.append("teardown")

    def build(_scenario: object, _environment: object, **kwargs: Any) -> Any:
        run_dir = kwargs["run_dir"]
        run_dirs.append(run_dir)

        def measured_then_release_fails() -> None:
            write_measurement_verdict(run_dir, "PASS")
            calls.append("measured")

        return FakeSonataWorkflow(
            on_run=measured_then_release_fails,
            error=RuntimeError("owned task release failed"),
        )

    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment", provision
    )
    _patch_both(monkeypatch, "build_scenario_workflow", build)
    monkeypatch.setattr(runner_module, "scenario_observers", lambda *_args: ())
    monkeypatch.setattr(
        tui_app,
        "default_tool_paths",
        lambda: replace(
            ToolPaths.from_roots(Path("/unused"), tmp_path), runs_dir=tmp_path
        ),
    )
    environment = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
    )
    scenario = Path("memory-soak-smoke-containerd.yaml")

    with pytest.raises(RuntimeError, match="INCONCLUSIVE"):
        NanofaasTUI(controller=RecordingController())._run_current_workflow(
            load_scenario(scenario), environment, scenario, False
        )

    assert calls == ["provision", "measured", "teardown"]
    terminal = json.loads((run_dirs[0] / "terminal.json").read_text())
    assert terminal["status"] == "INCONCLUSIVE"
    assert "owned task release failed" in terminal["reason"]


def test_a_tui_soak_that_measures_fail_is_sealed_and_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A clean run is sealed with the measured verdict, and FAIL is not a pass."""
    import json

    from nanolab.application.inputs import load_scenario
    from nanolab.config import EnvironmentConfig
    from nanolab.tasks.soak.workflow import write_measurement_verdict

    def build(_scenario: object, _environment: object, **kwargs: Any) -> Any:
        run_dir = kwargs["run_dir"]

        def measured_fail() -> None:
            write_measurement_verdict(run_dir, "FAIL")

        return FakeSonataWorkflow(on_run=measured_fail)

    monkeypatch.setattr(
        "nanolab.application.provisioning.provision_environment",
        lambda *_a, **_k: nullcontext(),
    )
    _patch_both(monkeypatch, "build_scenario_workflow", build)
    monkeypatch.setattr(runner_module, "scenario_observers", lambda *_args: ())
    monkeypatch.setattr(
        tui_app,
        "default_tool_paths",
        lambda: replace(
            ToolPaths.from_roots(Path("/unused"), tmp_path), runs_dir=tmp_path
        ),
    )
    environment = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
    )
    scenario = Path("memory-soak-smoke-containerd.yaml")

    with pytest.raises(RuntimeError, match="Soak FAIL"):
        NanofaasTUI(controller=RecordingController())._run_current_workflow(
            load_scenario(scenario), environment, scenario, False
        )

    (terminal,) = tmp_path.glob("*/terminal.json")
    assert json.loads(terminal.read_text())["status"] == "FAIL"


def test_a_tui_run_is_the_cli_run_with_its_directory_and_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Reproduced: the TUI kept its own run path, with no run directory or record."""
    import json

    from nanolab.application.inputs import load_scenario
    from nanolab.config import EnvironmentConfig

    built: list[dict[str, Any]] = []

    def build(_scenario: object, _environment: object, **kwargs: Any) -> Any:
        built.append(kwargs)
        return FakeSonataWorkflow()

    runner = "nanolab.runner."
    monkeypatch.setattr(runner + "check_run", _CHECK_RUN)
    monkeypatch.setattr(runner + "_write_run_metadata", _WRITE_RUN_METADATA)
    monkeypatch.setattr(runner + "provisioning_context", lambda *_a: nullcontext())
    monkeypatch.setattr(
        runner + "forward_run_urls",
        lambda _s, _e, control, prometheus, _stack: (control, prometheus),
    )
    monkeypatch.setattr(runner + "build_scenario_workflow", build)
    monkeypatch.setattr(runner + "scenario_observers", lambda *_args: ())
    monkeypatch.setattr(runner + "require_supported_runtimes", lambda *_args: None)
    monkeypatch.setattr(runner + "git_provenance", lambda _root: {})
    paths = replace(ToolPaths.from_roots(Path("/unused"), tmp_path), runs_dir=tmp_path)
    monkeypatch.setattr(tui_app, "default_tool_paths", lambda: paths)
    environment = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
    )
    scenario = Path("autoscaling-cycle-k8s.yaml")
    NanofaasTUI(controller=RecordingController())._run_current_workflow(
        load_scenario(scenario), environment, scenario, False
    )

    [run_dir] = tmp_path.glob("loadtest-*")
    assert built[0]["run_dir"] == run_dir
    metadata = json.loads((run_dir / "run-metadata.json").read_text())
    assert metadata["status"] == "passed"
    assert metadata["scenario"]["source"] == str(scenario)


def test_a_tui_run_is_refused_by_the_cli_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reproduced: the TUI ran a one-shot with --keep, which the CLI refuses."""
    from nanolab.application.inputs import load_scenario
    from nanolab.config import EnvironmentConfig
    from nanolab.runner import RunInputError

    monkeypatch.setattr(runner_module, "check_run", _CHECK_RUN)
    monkeypatch.setattr(
        runner_module,
        "execute_workflow",
        lambda **_kwargs: pytest.fail("a refused run must not start"),
    )
    environment = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
    )
    scenario = Path("one-shot-experiment.yaml")
    with pytest.raises(RunInputError, match="--keep is unsupported"):
        NanofaasTUI(controller=RecordingController())._run_current_workflow(
            load_scenario(scenario), environment, scenario, True
        )
