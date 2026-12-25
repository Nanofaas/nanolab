"""Resource ownership and isolation survive partial provisioning failure."""

from dataclasses import dataclass, field
from typing import Any, Literal

import pytest
from nanolab.api import acquire_now, release_now, resource_of
from sonata_engine import Task, TaskInputs, TaskOutcome, Workflow

from edgelab.config import OneShotEnvironment
from edgelab.config.settings import OneShotConfig
from edgelab.one_shot.infrastructure import build_one_shot_resources
from tests.catalog_fixture import make_function

pytestmark = pytest.mark.usefixtures("simulated_one_shot_host")


def config() -> OneShotConfig:
    return OneShotConfig.model_validate(
        {
            "provider": "multipass",
            "purpose": "workflow-validation",
            "nodes": [
                {"id": "edge-0", "kind": "edge"},
                {"id": "edge-1", "kind": "edge"},
                {"id": "cloud", "kind": "cloud"},
            ],
            "functions": {"f": {"input": {}}},
        }
    )


@dataclass
class Result:
    return_code: int = 0
    stdout: str = ""
    stderr: str = ""


@dataclass
class Provider:
    acquired: list[str] = field(default_factory=list)
    released: list[str] = field(default_factory=list)

    def vm_exists(self, request):
        return False

    def ensure_running(self, request):
        self.acquired.append(request.name)
        if len(self.acquired) == 3:
            raise RuntimeError("third VM failure")
        return Result()

    def connection_host(self, request):
        return "10.0.0." + str(len(self.acquired))

    def teardown(self, request):
        self.released.append(request.name)
        return Result()


class Observe(Task[None]):
    title = "Observe nodes"

    def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
        return TaskOutcome(value=None)


def test_third_acquire_failure_releases_already_acquired_in_reverse(
    tmp_path, monkeypatch
):
    provider = Provider()
    monkeypatch.setattr(
        "edgelab.one_shot.infrastructure.provider_for", lambda *args: provider
    )
    environment = OneShotEnvironment.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )
    resources = build_one_shot_resources(
        config(), environment, run_id="test", repo_root=tmp_path
    )
    workflow = Workflow("partial-failure")
    workflow.add(Observe(), requires=resources.vms)
    with pytest.raises(Exception, match="third VM failure"):
        workflow.run()
    assert provider.released == list(reversed(provider.acquired))


def test_node_names_are_distinct_and_scoped_to_each_run(tmp_path):
    environment = OneShotEnvironment.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )
    first = build_one_shot_resources(
        config(), environment, run_id="first", repo_root=tmp_path
    )
    second = build_one_shot_resources(
        config(), environment, run_id="second", repo_root=tmp_path
    )
    a = {node.request.name for node in first.nodes.values()}
    b = {node.request.name for node in second.nodes.values()}
    assert len(a) == 3 and a.isdisjoint(b)
    assert first.generator_location == "operator-host"


def test_existing_vm_is_neither_adopted_nor_deleted(tmp_path, monkeypatch):
    provider = Provider()
    monkeypatch.setattr(provider, "vm_exists", lambda request: True)
    monkeypatch.setattr(
        "edgelab.one_shot.infrastructure.provider_for", lambda *args: provider
    )
    environment = OneShotEnvironment.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )
    resources = build_one_shot_resources(
        config(), environment, run_id="test", repo_root=tmp_path
    )
    workflow = Workflow("existing-vm")
    workflow.add(Observe(), requires=resources.vms)
    with pytest.raises(RuntimeError, match="refusing to adopt"):
        workflow.run()
    assert provider.acquired == []
    assert provider.released == []


@pytest.mark.parametrize("relative", [False, True])
def test_runtime_plan_keeps_each_registration_on_its_own_vm(
    tmp_path, monkeypatch, relative
):
    from edgelab.config.scenario import OneShotScenario
    from edgelab.plans.common import add_one_shot_platforms

    scenario = OneShotScenario.model_validate(
        {
            "workflow": "one-shot-calibration",
            "backend": "container",
            "functions": ["one-shot-workload-rust"],
            "oneShot": {
                "provider": "multipass",
                "purpose": "workflow-validation",
                "nodes": [
                    {"id": "edge-0", "kind": "edge"},
                    {"id": "edge-1", "kind": "edge"},
                    {"id": "cloud", "kind": "cloud"},
                ],
                "functions": {
                    "one-shot-workload-rust": {
                        "input": {
                            "iterations": 1000,
                            "working_set_bytes": 4096,
                            "seed": 7,
                        }
                    }
                },
            },
        }
    )
    environment = OneShotEnvironment.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )
    make_function(tmp_path, "one-shot-workload", "rust")
    from pathlib import Path

    from edgelab.plans import common as one_shot_common

    original = one_shot_common.one_shot_platform

    def check_paths(*args, **kwargs):
        assert kwargs["run_dir"] == tmp_path
        return original(*args, **kwargs)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(one_shot_common, "one_shot_platform", check_paths)
    workflow = Workflow("runtime-preview")
    topology = add_one_shot_platforms(
        workflow,
        scenario,
        environment,
        run_dir=Path() if relative else tmp_path,
        repo_root=tmp_path,
    )
    assert len(topology.platforms) == 3
    assert len({node.request.name for node in topology.resources.nodes.values()}) == 3
    assert all(len(platform.functions) == 1 for platform in topology.platforms.values())
    workflow.add(Observe(), requires=topology.requires)
    assert workflow.compile().tasks[0].task.title == "Prepare the experiment operator"


def test_platform_builder_puts_logging_on_the_workbench_platform(tmp_path, monkeypatch):
    from edgelab.config.scenario import OneShotScenario
    from edgelab.one_shot.supervision import CampaignSupervision
    from edgelab.plans.common import add_one_shot_platforms

    settings = config().model_dump(by_alias=True)
    settings["functions"] = {"one-shot-workload-rust": {"input": {}}}
    settings["observability"] = {
        "logs": {
            "enabled": True,
            "backendOwned": True,
            "backendBind": "192.168.64.1",
            "endpoint": "http://192.168.64.1:3100/loki/api/v1/push",
        }
    }
    scenario = OneShotScenario.model_validate(
        {
            "workflow": "one-shot-calibration",
            "backend": "container",
            "functions": ["one-shot-workload-rust"],
            "oneShot": settings,
        }
    )
    environment = OneShotEnvironment.model_validate(
        {
            "provider": "multipass",
            "roles": {"stack": {"name": "one-shot"}},
        }
    )
    make_function(tmp_path, "one-shot-workload", "rust")
    supervisor = CampaignSupervision(tmp_path / "run")
    assets = tmp_path / "deploy/observability"
    assets.mkdir(parents=True)
    for name in ("fluent-bit-journal.conf", "parsers.conf"):
        (assets / name).write_text("# fixture\n")
    (assets / "loki.yaml").write_text("auth_enabled: false\n")
    original = supervisor.service_resource
    wrapped = {}

    def watch(resource, name, probe, **kwargs):
        result = original(resource, name, probe, **kwargs)
        wrapped[name] = result
        return result

    monkeypatch.setattr(supervisor, "service_resource", watch)
    workflow = Workflow("watch-wiring")
    topology = add_one_shot_platforms(
        workflow,
        scenario,
        environment,
        run_dir=tmp_path,
        repo_root=tmp_path,
        supervision=supervisor,
    )
    # Loki and the collectors are platform members; the workbench supervisor
    # watches them, so no in-process service probe wraps anything.
    assert wrapped == {}
    platform = topology.platform
    assert platform is not None and platform.loki is not None
    assert platform.resource in topology.requires
    for node in topology.resources.nodes:
        collector = platform.collectors[node]
        assert collector.title == f"Deploy log-collector-{node} on {node}"
        assert platform.loki in collector.requires
        # Collectors start before, and drain after, the control plane.
        assert platform.resource in topology.endpoints[node].requires
    workflow.add(Observe(), requires=topology.requires)
    assert workflow.compile().tasks
    assert not supervisor.checks  # constructing/compiling never acquires services


def test_site_nodes_are_scraped_through_their_published_exporters(
    tmp_path, monkeypatch
):
    """Site exporters are scraped at published ports; collectors use routes."""
    from dataclasses import replace

    from edgelab.config.environment import MultipassSite, OperatorLogging
    from edgelab.config.scenario import OneShotScenario
    from edgelab.one_shot.sites import SiteHost
    from edgelab.plans import common as one_shot_common

    settings = config().model_dump(by_alias=True)
    settings["functions"] = {"one-shot-workload-rust": {"input": {}}}
    settings["observability"] = {
        "logs": {
            "enabled": True,
            "backendOwned": True,
            "backendBind": "192.168.64.1",
            "endpoint": "http://192.168.64.1:3100/loki/api/v1/push",
        }
    }
    scenario = OneShotScenario.model_validate(
        {
            "workflow": "one-shot-calibration",
            "backend": "container",
            "functions": ["one-shot-workload-rust"],
            "oneShot": settings,
        }
    )
    environment = OneShotEnvironment.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    ).model_copy(
        update={"operator_logging": OperatorLogging.model_validate({"cpus": [5]})}
    )
    site = SiteHost(
        MultipassSite.model_validate(
            {
                "ssh": "spark",
                "address": "149.132.179.35",
                "vmSshKey": "~/.ssh/k",
                "architecture": "arm64",
            }
        ),
        "spark",
    )
    real_resources = one_shot_common.build_one_shot_resources

    def on_a_site(*args, **kwargs):
        built = real_resources(*args, **kwargs)
        nodes = {
            key: replace(node, site_host=site, ordinal=index)
            for index, (key, node) in enumerate(built.nodes.items(), start=1)
        }
        return replace(built, nodes=nodes)

    routes = {}

    def log_routes(resources, *_args, **_kwargs):
        for key in resources.nodes:
            routes[key] = resource_of(
                f"route {key}", lambda _i: "", lambda _i, _v: None
            )
        return routes

    seen = {}
    real_platform = one_shot_common.one_shot_platform

    def platform(*args, **kwargs):
        seen.update(kwargs)
        return real_platform(*args, **kwargs)

    monkeypatch.setattr(one_shot_common, "build_one_shot_resources", on_a_site)
    monkeypatch.setattr(one_shot_common, "log_routes", log_routes)
    monkeypatch.setattr(one_shot_common, "one_shot_platform", platform)
    monkeypatch.setenv("NANOLAB_WORKSPACE", str(tmp_path / "workspace"))
    make_function(tmp_path, "one-shot-workload", "rust")
    assets = tmp_path / "deploy/observability"
    assets.mkdir(parents=True)
    for name in ("fluent-bit-journal.conf", "parsers.conf"):
        (assets / name).write_text("# fixture\n")
    (assets / "loki.yaml").write_text("auth_enabled: false\n")
    topology = one_shot_common.add_one_shot_platforms(
        Workflow("site-forwards"),
        scenario,
        environment,
        run_dir=tmp_path / "run",
        repo_root=tmp_path,
    )
    assert seen["forwards"] == {
        "edge-0": {
            "node-exporter": "149.132.179.35:19201",
            "cadvisor": "149.132.179.35:19301",
        },
        "edge-1": {
            "node-exporter": "149.132.179.35:19202",
            "cadvisor": "149.132.179.35:19302",
        },
        "cloud": {
            "node-exporter": "149.132.179.35:19203",
            "cadvisor": "149.132.179.35:19303",
        },
    }
    assert seen["log_endpoints"] is routes
    assert seen["operator_logging"] is environment.operator_logging
    assert topology.platform is not None
    for key, route in routes.items():
        assert route in topology.platform.collectors[key].requires


def test_bootstrap_uses_acquired_vm_address(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from types import SimpleNamespace

    from nanolab.api import VmInfo
    from sonata_engine import TaskInputs

    from edgelab.plans.common import _bootstrap

    environment = OneShotEnvironment.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )
    resources = build_one_shot_resources(
        config(), environment, run_id="test", repo_root=tmp_path
    )
    node = resources.nodes["edge-0"]
    cloud_init_calls = []

    def cloud_init(argv, **_kwargs):
        cloud_init_calls.append(argv)
        return SimpleNamespace(returncode=0, stdout='{"status":"done"}', stderr="")

    monkeypatch.setattr("edgelab.plans.common.subprocess.run", cloud_init)
    from sonata_tasks.ansible import AnsiblePlaybookTask

    observed = []
    monkeypatch.setattr(
        AnsiblePlaybookTask, "run", lambda task, inputs: observed.append(task)
    )
    resource = _bootstrap(node, tmp_path, run_dir=tmp_path)
    inputs = TaskInputs._for_resources(
        {
            node.vm: VmInfo(
                name=node.request.name or "missing",
                host="10.0.0.9",
                user="ubuntu",
                home="/home/ubuntu",
            )
        },
        {node.vm},
    )
    acquire_now(resource, inputs)
    assert cloud_init_calls[0][:3] == ("multipass", "exec", node.request.name)
    task = observed[0]
    path = task.argv[task.argv.index("-i") + 1]
    assert (
        json.loads(Path(path).read_text())["all"]["hosts"]["edge-0"]["ansible_host"]
        == "10.0.0.9"
    )


@pytest.mark.parametrize("fault", [None, "inspect-timeout", "save-timeout"])
def test_image_archive_keeps_all_named_images_for_oci_import(
    tmp_path, monkeypatch, fault
):
    import subprocess
    from pathlib import Path
    from types import SimpleNamespace

    from sonata_engine import TaskInputs

    from edgelab.config.scenario import OneShotScenario
    from edgelab.plans.common import add_one_shot_platforms

    scenario = OneShotScenario.model_validate(
        {
            "workflow": "one-shot-calibration",
            "backend": "container",
            "functions": ["one-shot-workload-rust"],
            "oneShot": {
                "provider": "multipass",
                "purpose": "workflow-validation",
                "nodes": [
                    {"id": "edge-0", "kind": "edge"},
                    {"id": "edge-1", "kind": "edge"},
                    {"id": "cloud", "kind": "cloud"},
                ],
                "functions": {"one-shot-workload-rust": {"input": {}}},
            },
        }
    )
    environment = OneShotEnvironment.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )
    make_function(tmp_path, "one-shot-workload", "rust")
    workflow = Workflow("archive")
    topology = add_one_shot_platforms(
        workflow, scenario, environment, run_dir=tmp_path, repo_root=tmp_path
    )
    workflow.add(Observe(), requires=topology.requires)
    archive = next(
        task.resource
        for task in workflow.compile().tasks
        if task.kind == "acquire"
        and task.resource is not None
        and task.resource.title.startswith("Archive digest")
    )
    report = tmp_path / "distribution.json"
    report.write_text("{}")
    images = [
        SimpleNamespace(id="sha256:" + "a" * 64, reference="cp:tag"),
        SimpleNamespace(id="sha256:" + "b" * 64, reference="fn:tag"),
    ]
    built = SimpleNamespace(
        report=report, components=[SimpleNamespace(image=image) for image in images]
    )
    calls = []

    def execute(argv, **kwargs):
        calls.append(argv)
        assert kwargs.get("timeout", 0) > 0
        if argv[:2] == ("docker", "save"):
            Path(argv[argv.index("--output") + 1]).write_bytes(b"saved-images")
            if fault == "save-timeout":
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        elif fault == "inspect-timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        reference = argv[-1]
        return SimpleNamespace(
            stdout=(images[0].id if reference == "cp:tag" else images[1].id).encode()
        )

    monkeypatch.setattr("edgelab.plans.common.subprocess.run", execute)
    original = archive.requires[0]
    inputs = TaskInputs._for_resources({original: built}, {original})
    if fault:
        with pytest.raises(subprocess.TimeoutExpired):
            acquire_now(archive, inputs)
        assert not (tmp_path / "images.tar").exists()
        assert not (tmp_path / "images.tar.partial").exists()
        assert not (tmp_path / "runtime-distribution.json").exists()
        return
    assert acquire_now(archive, inputs).read_bytes() == b"saved-images"
    saved = next(argv for argv in calls if argv[:2] == ("docker", "save"))
    assert saved[-2:] == ("cp:tag", "fn:tag")


@pytest.mark.parametrize("edge_count", [2, 5])
@pytest.mark.parametrize("failure", [None, "transfer", "image", "socket"])
@pytest.mark.parametrize("node_id", ["edge-0", "cloud"])
@pytest.mark.parametrize("terminal_queueing", [False, True])
@pytest.mark.parametrize("baseline", [False, True])
@pytest.mark.parametrize("scientific", [False, True])
@pytest.mark.parametrize("forecast_max_age_seconds", [None, 4110])
@pytest.mark.parametrize(
    "forecaster", [None, (10, {"history": "360", "ari.order": "6"})]
)
def test_control_plane_namespace_and_compensated_cleanup(
    tmp_path,
    edge_count,
    monkeypatch,
    failure,
    node_id,
    terminal_queueing,
    baseline,
    scientific,
    forecast_max_age_seconds,
    forecaster,
):
    _assert_control_plane_launch(
        tmp_path,
        edge_count,
        monkeypatch,
        failure,
        node_id,
        terminal_queueing,
        baseline,
        scientific,
        forecast_max_age_seconds,
        forecaster,
    )


def _assert_control_plane_launch(
    tmp_path,
    edge_count,
    monkeypatch,
    failure,
    node_id,
    terminal_queueing,
    baseline,
    scientific,
    forecast_max_age_seconds,
    forecaster,
    runtime="java",
    category: Literal["scheduler", "execution"] = "scheduler",
    expected_error=None,
    rust_modules=None,
):
    import json
    from pathlib import Path

    import httpx
    from nanolab.api import RecipeDistribution, VmInfo
    from nanolab.tasks.recipes.workflow import RecipeComponent, RecipeImage
    from sonata_engine import Resource, TaskInputs
    from sonata_tasks.ansible import AnsiblePlaybookTask

    from edgelab.config.settings import OneShotLogs
    from edgelab.plans.common import REQUIRED_MODULES, _control_plane

    environment = OneShotEnvironment.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )
    settings = config()
    settings.observability.logs = OneShotLogs(queueLogger=category)
    settings.nodes.extend(
        settings.nodes[0].model_copy(update={"id": f"edge-{index}"})
        for index in range(2, edge_count)
    )
    resources = build_one_shot_resources(
        settings, environment, run_id="socket", repo_root=tmp_path
    )
    node = resources.nodes[node_id]
    monkeypatch.setattr(
        node.provider,
        "transfer_to",
        lambda *_a, **_k: pytest.fail("runtime transfer must use Ansible"),
    )
    monkeypatch.setattr(
        node.provider,
        "exec_argv",
        lambda *_a, **_k: pytest.fail("runtime lifecycle must use Ansible"),
    )
    calls = []

    def execute(task, inputs):
        path = next(
            arg.removeprefix("runtime_vars=")
            for arg in task.argv
            if arg.startswith("runtime_vars=")
        )
        values = json.loads(Path(path).read_text())
        calls.append(values)
        if values["runtime_action"] == "deploy" and failure:
            raise RuntimeError(f"{failure} failed")
        if values["runtime_action"] == "undeploy":
            Path(values["runtime_log_file"]).write_text("retained control-plane log")

    monkeypatch.setattr(AnsiblePlaybookTask, "run", execute)
    monkeypatch.setattr(
        "edgelab.one_shot.runtime.ensure_installed", lambda: Path("/coll")
    )
    bootstrap = resource_of("bootstrap", lambda _: None, lambda *args: None)
    distribution: Resource[Any] = resource_of(
        "distribution", lambda _: None, lambda *args: None
    )
    archive: Resource[Any] = resource_of("archive", lambda _: None, lambda *args: None)
    image = RecipeImage("cp:tag", "sha256:" + "a" * 64, "built", None)
    monkeypatch.setattr(
        "edgelab.plans.common.archive_image_ids",
        lambda *args: {"cp:tag": {image.id}},
    )
    component = RecipeComponent(
        kind="control-plane",
        name="control-plane",
        sdk=runtime,
        mode="jvm" if runtime == "java" else "rust",
        image=image,
        variant=None,
        optimization=None,
    )
    built = RecipeDistribution(
        tmp_path / "distribution.json",
        "",
        "tag",
        None,
        tuple(REQUIRED_MODULES) if rust_modules is None else rust_modules,
        (component,),
    )
    values: dict[Resource[Any], Any] = {
        other.vm: VmInfo(
            name=other.request.name or "missing",
            host="10.0.0.1",
            user="ubuntu",
            home="/home/ubuntu",
        )
        for other in resources.nodes.values()
    }
    (tmp_path / "images.tar").write_bytes(b"image archive")
    values.update({distribution: built, archive: tmp_path / "images.tar"})
    http = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={}))
    )
    monkeypatch.setattr("edgelab.plans.common.httpx.Client", lambda **kwargs: http)
    resource = _control_plane(
        node,
        resources,
        bootstrap=bootstrap,
        distribution=distribution,
        archive=archive,
        run_dir=tmp_path,
        terminal_queueing=terminal_queueing,
        logs_enabled=terminal_queueing,
        settings=settings,
        scientific=scientific,
        forecast_max_age_seconds=forecast_max_age_seconds,
        **(
            {
                "forecast_window_seconds": forecaster[0],
                "forecast_properties": forecaster[1],
            }
            if forecaster
            else {}
        ),
        baseline_depth=2 if baseline else None,
    )

    inputs = TaskInputs._for_resources(values, set(values))
    if expected_error:
        with pytest.raises(ValueError, match=expected_error):
            acquire_now(resource, inputs)
        assert not calls
        return
    if failure:
        with pytest.raises((RuntimeError, ValueError), match=r"transfer|image|socket"):
            acquire_now(resource, inputs)
    else:
        url = acquire_now(resource, inputs)
        deployed = next(call for call in calls if call["runtime_action"] == "deploy")
        launch = deployed["runtime_command"]
        if edge_count == 5:
            assert "--nanofaas.p2p.max-concurrent-requests=8" in launch
        else:
            assert not any("max-concurrent-requests" in arg for arg in launch)
        assert deployed["runtime_control_image"] == "cp:tag"
        # The control plane also calls the replicas there: 0.0.0.0 is refused.
        assert "--nanofaas.container-local.bind-host=10.0.0.1" in launch
        assert deployed["runtime_images"] == [
            {"reference": "cp:tag", "ids": [image.id]}
        ]
        if scientific:
            assert deployed["runtime_cpus"] == 0.35
            assert deployed["runtime_memory"] == "768m"
        else:
            assert "runtime_cpus" not in deployed
        assert deployed["runtime_logs"] == terminal_queueing
        if terminal_queueing:
            assert deployed["runtime_env"]["NANOFAAS_LOG_FORMAT"] == "json"
        assert deployed["runtime_env"]["DOCKER_HOST"] == "unix:///var/run/docker.sock"
        queued = terminal_queueing or (baseline and node_id != "cloud")
        assert f"--sync-queue.enabled={str(queued).lower()}" in launch
        assert "--nanofaas.admission.profile=SYNC_QUEUE" in launch
        if runtime == "rust":
            assert "--metrics-profile=advanced" in launch
            assert "--listen=0.0.0.0:8080" in launch
            assert "--management-listen=0.0.0.0:9090" in launch
            assert not any(
                arg.startswith(
                    (
                        "--logging.",
                        "--server.port=",
                        "--management.server.port=",
                        "--nanofaas.p2p.seeds[",
                    )
                )
                for arg in launch
            )
            if node_id != "cloud":
                assert [
                    arg for arg in launch if arg.startswith("--nanofaas.p2p.seeds=")
                ] == [
                    "--nanofaas.p2p.seeds="
                    + ",".join(["10.0.0.1:14200"] * (edge_count - 1))
                ]
            assert "--nanofaas.log.level=WARN" in launch
            assert ("--nanofaas.queue-observation=true" in launch) == terminal_queueing
        else:
            assert "--nanofaas.metrics.profile=advanced" in launch
            assert "--logging.level.root=WARN" in launch
            logger = f"it.unimib.datai.nanofaas.{category}.QueueObservation"
            assert (f"--logging.level.{logger}=INFO" in launch) == terminal_queueing
        ages = [
            argument
            for argument in launch
            if argument.startswith("--nanofaas.forecasting.max-age=")
        ]
        rust_edge = runtime == "rust" and node_id != "cloud"
        expected_age = (
            f"{forecast_max_age_seconds}s"
            if forecast_max_age_seconds is not None
            else "5m"
            if rust_edge
            else None
        )
        assert ages == (
            [f"--nanofaas.forecasting.max-age={expected_age}"] if expected_age else []
        )
        required = [
            "--nanofaas.offload.one-shot.peer-timeout=500ms",
            "--nanofaas.offload.one-shot.preparation-budget=5s",
            "--nanofaas.offload.one-shot.clock-threshold=100ms",
            "--nanofaas.offload.one-shot.clock-max-age=5m",
        ]
        for option in required:
            assert launch.count(option) == int(rust_edge)
        forecasting = [
            argument
            for argument in launch
            if argument.startswith(
                (
                    "--nanofaas.forecasting.window=",
                    "--nanofaas.forecasting.history=",
                    "--nanofaas.forecasting.ari.",
                )
            )
        ]
        assert forecasting == (
            [
                "--nanofaas.forecasting.window=10s",
                "--nanofaas.forecasting.history=360",
                "--nanofaas.forecasting.ari.order=6",
            ]
            if forecaster
            else ["--nanofaas.forecasting.window=1s"]
        )
        if baseline and node_id != "cloud":
            assert "--nanofaas.offload.target-url=http://10.0.0.1:8080" in launch
            assert "--sync-queue.max-depth=2" in launch
        release_now(resource, inputs, url)
    assert (
        tmp_path / f"{node.config.id}-control-plane.log"
    ).read_text() == "retained control-plane log"
    assert calls[-1]["runtime_action"] == "undeploy"


@pytest.mark.parametrize(
    ("capacity", "reason"), [((2, 100000), "CPU"), ((128, 1024), "memory")]
)
def test_topology_rejects_host_resource_overcommit(
    tmp_path, monkeypatch, capacity, reason
):
    monkeypatch.setattr(
        "edgelab.one_shot.infrastructure.host_capacity", lambda: capacity
    )
    environment = OneShotEnvironment.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )
    with pytest.raises(ValueError, match=reason):
        build_one_shot_resources(
            config(), environment, run_id="capacity", repo_root=tmp_path
        )


def test_runtime_lookup_uses_function_label_scoped_to_owned_vm(tmp_path, monkeypatch):
    from nanolab.api import VmInfo

    from edgelab.tasks.preflight import runtime_endpoint

    environment = OneShotEnvironment.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )
    resources = build_one_shot_resources(
        config(), environment, run_id="labels", repo_root=tmp_path
    )
    node = resources.nodes["edge-0"]
    observed = []

    def inspect(**kwargs):
        observed.append(kwargs["function"])
        return {"NetworkSettings": {"Ports": {"8080/tcp": [{"HostPort": "18080"}]}}}

    monkeypatch.setattr("edgelab.tasks.preflight.inspect_managed_container", inspect)
    inputs = TaskInputs._for_resources(
        {
            node.vm: VmInfo(
                name=node.request.name or "missing",
                host="10.0.0.9",
                user="ubuntu",
                home="/home/ubuntu",
            )
        },
        {node.vm},
    )
    endpoint, _ = runtime_endpoint(node, "f", inputs=inputs)
    assert endpoint == "http://10.0.0.9:18080"
    assert observed == [f"{node.request.name}/f"]


def test_node_transport_errors_and_executor_results_remain_distinct(
    tmp_path, monkeypatch
):
    from sonata_tasks.execution.models import CommandTaskSpec

    from edgelab.one_shot.infrastructure import NodeExecutor

    environment = OneShotEnvironment.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "one-shot"}}}
    )
    node = build_one_shot_resources(
        config(), environment, run_id="transport", repo_root=tmp_path
    ).nodes["edge-0"]
    monkeypatch.setattr(
        node.provider,
        "exec_argv",
        lambda *_args, **_kwargs: Result(return_code=1, stderr="VM transport failure"),
    )
    with pytest.raises(RuntimeError, match="edge-0: VM transport failure"):
        node.command(("docker", "ps"))
    executor = NodeExecutor(node)
    assert executor.binding_key("host") == "multipass:" + str(node.request.name)
    task = CommandTaskSpec(
        task_id="inspect", summary="Inspect runtime", argv=("docker", "ps"), role="host"
    )
    assert executor.run(task).status == "failed"


def test_bundled_comparison_recipe_contains_real_sync_queue_module():
    from importlib.resources import files

    import yaml

    recipe = yaml.safe_load(
        files("edgelab")
        .joinpath("assets/presets/recipes/one-shot-jvm.yaml")
        .read_text()
    )
    assert "sync-queue" in recipe["controlPlane"]["modules"]


def test_sync_queue_limits_reach_the_control_plane_only_when_set():
    from types import SimpleNamespace

    from edgelab.config.settings import SyncQueueLimits
    from edgelab.plans.common import sync_queue_arguments

    assert sync_queue_arguments(None) == []
    assert sync_queue_arguments(SimpleNamespace(sync_queue=None)) == []
    limits = SyncQueueLimits.model_validate(
        {"maxEstimatedWaitSeconds": 4, "maxQueueWaitSeconds": 4}
    )
    assert sync_queue_arguments(SimpleNamespace(sync_queue=limits)) == [
        "--sync-queue.max-estimated-wait=4s",
        "--sync-queue.max-queue-wait=4s",
    ]
    with pytest.raises(ValueError, match="greater than or equal to 1"):
        SyncQueueLimits.model_validate(
            {"maxEstimatedWaitSeconds": 0, "maxQueueWaitSeconds": 4}
        )


def test_the_supervisor_is_attached_once_the_control_planes_are_up():
    from types import SimpleNamespace
    from typing import cast

    from sonata_engine import Members

    from edgelab.plans.common import workbench_supervision
    from edgelab.workbench.components import Deployed

    composite = resource_of("platform", lambda _i: None, lambda _i, _v: None)
    supervisor = resource_of("supervisor", lambda _i: None, lambda _i, _v: None)
    endpoint = resource_of("endpoint", lambda _i: None, lambda _i, _v: None)
    targets = {
        "up.node.edge-1": {
            "kind": "scrape_up",
            "params": {"job": "node"},
            "toleratedSeconds": 300,
        },
        "running.control-plane.edge-1": {
            "kind": "container_running",
            "params": {"name": "cp", "node": "edge-1"},
            "toleratedSeconds": 0,
        },
    }
    calls: list = []
    platform = SimpleNamespace(
        resource=composite,
        supervisor=supervisor,
        prometheus=(prometheus := resource_of("p", lambda _i: None, lambda *_: None)),
        loki=None,
        targets=targets,
        record_supervisor_status=lambda values: calls.append(("status", values)),
    )

    class Supervision:
        cadence = 5.0

        def announce(self, **endpoints):
            calls.append(("announce", endpoints))

        def attach(self, client, *, tolerated_seconds):
            calls.append(("attach", client.url, client.timeout, tolerated_seconds))

        def watch_remote(self, name, kind, params, *, tolerated_seconds):
            calls.append(("watch", name, kind, params, tolerated_seconds))

        def unwatch(self, name):
            calls.append(("unwatch", name))

    resource = workbench_supervision(
        cast(Any, platform), Supervision(), requires=(endpoint,)
    )
    assert resource.requires == (composite, endpoint)
    members = Members(
        {
            "supervisor": Deployed(
                "operator", "s", "supervisor", "http://127.0.0.1:8099"
            ),
            prometheus.title: Deployed(
                "operator", "p", "prometheus", "http://127.0.0.1:9090"
            ),
        }
    )
    inputs = cast(Any, SimpleNamespace(resource=lambda _r: members))
    acquire_now(resource, inputs)
    assert calls == [
        # The supervisor is on the operator's loopback: not a remote node.
        ("attach", "http://127.0.0.1:8099", 2.0, 30),
        ("watch", "up.node.edge-1", "scrape_up", {"job": "node"}, 300),
        (
            "watch",
            "running.control-plane.edge-1",
            "container_running",
            {"name": "cp", "node": "edge-1"},
            0,
        ),
        ("announce", {"prometheus": "http://127.0.0.1:9090", "loki": None}),
    ]
    calls.clear()
    release_now(resource, inputs, None)
    assert calls == [
        # Nobody may start reading what is about to stop.
        ("announce", {"prometheus": None, "loki": None}),
        # Recorded while every target is still there.
        ("status", members),
        ("unwatch", "up.node.edge-1"),
        ("unwatch", "running.control-plane.edge-1"),
        ("unwatch", "workbench"),
    ]


def test_an_unreadable_supervisor_status_still_detaches():
    """The platform's own status step retries what detach could not record."""
    from types import SimpleNamespace
    from typing import cast

    from edgelab.plans.common import workbench_supervision

    composite = resource_of("platform", lambda _i: None, lambda _i, _v: None)

    def unreachable(_values):
        raise OSError("connection refused")

    platform = SimpleNamespace(
        resource=composite,
        supervisor=None,
        targets={"up.node.edge-1": {}},
        record_supervisor_status=unreachable,
    )
    unwatched: list = []
    supervision = SimpleNamespace(
        unwatch=unwatched.append, announce=lambda **_endpoints: None
    )
    resource = workbench_supervision(cast(Any, platform), supervision, requires=())
    inputs = cast(Any, SimpleNamespace(resource=lambda _r: None))
    release_now(resource, inputs, None)
    assert unwatched == ["up.node.edge-1", "workbench"]


@pytest.mark.parametrize("logs_enabled", [False, True])
def test_rust_edge_respects_explicit_forecast_age(tmp_path, monkeypatch, logs_enabled):
    _assert_control_plane_launch(
        tmp_path,
        3,
        monkeypatch,
        None,
        "edge-0",
        logs_enabled,
        False,
        False,
        4110,
        None,
        runtime="rust",
    )


@pytest.mark.parametrize(
    ("runtime", "category", "enabled", "node_id", "edge_count", "modules", "error"),
    [
        ("java", "scheduler", True, "cloud", 2, None, None),
        ("java", "execution", True, "cloud", 2, None, None),
        ("rust", "scheduler", True, "edge-0", 3, None, None),
        ("rust", "scheduler", False, "cloud", 2, None, None),
        ("rust", "execution", True, "cloud", 2, None, "queue observation"),
        ("unknown", "scheduler", True, "cloud", 2, None, "control plane"),
        ("rust", "scheduler", True, "edge-0", 5, None, "p2p request limit"),
        ("rust", "scheduler", True, "edge-0", 2, ("sync-queue",), "requires modules"),
    ],
)
def test_queue_observation_launch_uses_distribution_metadata(
    tmp_path,
    monkeypatch,
    runtime,
    category,
    enabled,
    node_id,
    edge_count,
    modules,
    error,
):
    _assert_control_plane_launch(
        tmp_path,
        edge_count,
        monkeypatch,
        None,
        node_id,
        enabled,
        False,
        False,
        None,
        None,
        runtime,
        category,
        expected_error=error,
        rust_modules=modules,
    )


def test_recipe_distribution_requires_explicit_rust_build_mode(tmp_path):
    import hashlib
    import json

    from nanolab.api import read_distribution

    recipe = tmp_path / "recipe.yml"
    report = tmp_path / "distribution.json"
    component = {
        "kind": "control-plane",
        "name": "control-plane",
        "sdk": "rust",
        "mode": "rust",
        "image": {
            "reference": "nanofaas/demo/control-plane:local",
            "id": "sha256:" + "a" * 64,
            "status": "built",
        },
    }

    def read(build_mode):
        recipe.write_text(
            "schemaVersion: 3\nname: demo\ncontrolPlane:\n"
            f"  build: {{mode: {build_mode}}}\n"
            "  container: {image: control-plane}\n"
        )
        report.write_text(
            json.dumps(
                {
                    "schemaVersion": 2,
                    "recipe": {
                        "schemaVersion": 3,
                        "sha256": hashlib.sha256(recipe.read_bytes()).hexdigest(),
                    },
                    "tag": "local",
                    "modules": [],
                    "components": [component],
                }
            )
        )
        return read_distribution(report, recipe=recipe, tag="local", published=False)

    assert read("rust").control_plane().sdk == "rust"
    with pytest.raises(ValueError, match="components differ from recipe"):
        read("jvm")
    component["sdk"] = "java"
    with pytest.raises(ValueError, match="components differ from recipe"):
        read("rust")
